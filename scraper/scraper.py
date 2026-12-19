"""
Rochdale Daily autonomous local-news pipeline.

The pipeline:
- checks public RSS feeds, public news pages, selected local organisations,
  social accounts, live service pages and Google News RSS searches every run;
- searches the borough, townships, wards and named neighbourhoods;
- keeps the original source date and rejects stale, undated and non-local material;
- cross-references similar reports before asking OpenAI for an original article;
- publishes crime, police and court material automatically when it passes the same
  source, date, locality, duplication and minimum-content checks as other stories;
- falls back to an attributed source-led brief when an AI rewrite is unavailable,
  invalid or declined, so crime candidates are not silently discarded;
- protects identities that must not be exposed, including children and sexual-
  offence complainants, without putting ordinary crime reports into an approval queue;
- adds a standing correction and right-to-reply invitation;
- uses the original publisher image where one is supplied, with visible source attribution;
- falls back to locally stored category artwork only when no usable source image exists.

The pipeline does not use a crime review queue. All published facts remain attributed
and must come from the cited source records.
"""
from __future__ import annotations
from source_presentation import clean_candidate_public_text, is_subtle_source, sanitise_article
from house_style import STYLE_VERSION
from reader_copy import clean_social_headline, tidy_paragraphs
from newsroom_source_policy import is_non_article_service_page
from excerpt_clip import clip
import editorial_upgrade
import local_impact
from editorial_upgrade import (
    useful_links_html,
    verified_useful_links,
    SERVICE_SENTENCE_RE,
    SYMPATHY_SENTENCE_RE,
    article_word_count as editorial_word_count,
    compact_records as editorial_compact_records,
    deterministic_category as editorial_category,
    enrich_records as editorial_enrich_records,
    integrity_issues as editorial_integrity_issues,
    quality_issues as editorial_quality_issues,
    request_article as editorial_request_article,
    strip_service_furniture,
)
import hashlib
import io
import html
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.robotparser
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote_plus, urljoin, urlparse, urlunparse
import feedparser
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
from openai import OpenAI
from PIL import Image, ImageOps, UnidentifiedImageError
from dateparser.search import search_dates
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from search_queries import build_search_query_specs
from google_news_resolver import is_google_wrapper, resolve_wrappers
from locations import LOCATION_BY_SLUG
from food_hygiene import fetch_current_low_ratings, roundup_article_fields, roundup_paragraphs, plan_single_ratings, rating_source_url, single_rating_story, postcode_area, empty_state as food_hygiene_empty_state
import primary_data
from register_watch import cqc_candidates as register_cqc_candidates, load_state as register_load_state, ofsted_candidates as register_ofsted_candidates, save_state as register_save_state
ROOT = Path(__file__).resolve().parents[1]
OUTPUT_FILE = ROOT / 'articles.json'

# Why a selected candidate produced no article. Each reason is already written
# to the run log, but logs die with the run, so there has never been a way to
# tell a newsroom correctly refusing thin copy from one whose quality rules have
# quietly become unmeetable. Tallied here and committed in scraper_status.json.
REWRITE_SKIP_REASONS: Counter[str] = Counter()
_REWRITE_SKIP_LOCK = threading.Lock()


def note_rewrite_skip(reason: str) -> None:
    """Record one reason a candidate produced no publishable article."""
    key = re.sub(r'https?://\S+', '<url>', str(reason or 'unspecified'))
    key = re.sub(r'\s+', ' ', key).strip()[:120] or 'unspecified'
    with _REWRITE_SKIP_LOCK:
        REWRITE_SKIP_REASONS[key] += 1
    # The tally above says how often a reason occurred but not to WHICH story.
    # Each rewrite runs start-to-finish on one worker thread, so a thread-local
    # list attributes the reason to the candidate being processed. The rewrite
    # ledger uses it to remember the verdict instead of asking again next run.
    captured = getattr(_REWRITE_SKIP_CAPTURE, 'reasons', None)
    if captured is not None:
        captured.append(key)


_REWRITE_SKIP_CAPTURE = threading.local()

# Stories that ran despite a house-style failure. This is the ledger that keeps
# the relaxed gate honest: if a check appears here constantly it is either
# miscalibrated and should be fixed, or the model needs better instruction. It
# must never become a quiet way of lowering the paper's standards.
STYLE_ISSUES_PUBLISHED: Counter[str] = Counter()


def note_style_issue(reason: str) -> None:
    """Record one house-style failure that was published rather than spiked."""
    key = re.sub(r'https?://\S+', '<url>', str(reason or 'unspecified'))
    key = re.sub(r'\s+', ' ', key).strip()[:120] or 'unspecified'
    with _REWRITE_SKIP_LOCK:
        STYLE_ISSUES_PUBLISHED[key] += 1

LOG_FILE = ROOT / 'scraper' / 'scraper.log'
OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'gpt-4o-mini')
AI_REWRITE_REQUIRED = False
MAX_NEWS_AGE_HOURS = max(1, int(os.getenv('MAX_NEWS_AGE_HOURS', '14')))
# articles.json is the permanent archive. Freshness only controls discovery/front-page
# selection; it must never prune previously published records.
RETENTION_DAYS = None
MAX_PUBLISHED_ARTICLES = None
MAX_AI_ARTICLES_PER_RUN = int(os.getenv('MAX_AI_ARTICLES_PER_RUN', '30'))
MAX_AI_ARTICLES_INITIAL = int(os.getenv('MAX_AI_ARTICLES_INITIAL', '60'))
REQUEST_TIMEOUT = int(os.getenv('REQUEST_TIMEOUT', '12'))
GOOGLE_NEWS_REQUEST_DELAY_SECONDS = float(os.getenv('GOOGLE_NEWS_REQUEST_DELAY_SECONDS', '1.5'))
DISCOVERY_LINKS_PER_SOURCE = int(os.getenv('DISCOVERY_LINKS_PER_SOURCE', '40'))
RSS_ITEMS_PER_SOURCE = int(os.getenv('RSS_ITEMS_PER_SOURCE', '100'))
GOOGLE_SEARCH_QUERY_LIMIT = int(os.getenv('GOOGLE_SEARCH_QUERY_LIMIT', '128'))
GOOGLE_NEWS_BLOCK_LIMIT = int(os.getenv('GOOGLE_NEWS_BLOCK_LIMIT', '3'))
DISCOVERY_PAGE_LIMIT = int(os.getenv('DISCOVERY_PAGE_LIMIT', '3'))
DISCOVERY_WORKERS = int(os.getenv('DISCOVERY_WORKERS', '16'))
# Threads used to fetch the listing pages themselves. Kept separate from
# DISCOVERY_WORKERS so the number of index fetches can be tuned without
# changing how hard individual articles are fetched.
DISCOVERY_LINK_WORKERS = int(os.getenv('DISCOVERY_LINK_WORKERS', '12'))
AI_WORKERS = int(os.getenv('AI_WORKERS', '6'))
MIN_LIVE_STORIES = int(os.getenv('MIN_LIVE_STORIES', '30'))
MIN_BALANCED_SELECTION_LIMIT = int(os.getenv('MIN_BALANCED_SELECTION_LIMIT', '40'))
MAX_SELECTED_PER_SOURCE = max(12, int(os.getenv('MAX_SELECTED_PER_SOURCE', '12')))
MAX_SELECTED_PER_CATEGORY = max(20, int(os.getenv('MAX_SELECTED_PER_CATEGORY', '20')))
HTTP_POOL_CONNECTIONS = int(os.getenv('HTTP_POOL_CONNECTIONS', '64'))
HTTP_POOL_MAXSIZE = int(os.getenv('HTTP_POOL_MAXSIZE', '64'))
STATUS_FILE = ROOT / 'scraper_status.json'
GENERATED_IMAGE_DIR = ROOT / 'assets' / 'img' / 'generated'
GENERATED_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
RESPECT_ROBOTS = True
USE_SOURCE_IMAGES = os.getenv('USE_SOURCE_IMAGES', 'true').lower() not in {'0', 'false', 'no', 'off'}
RIGHT_TO_REPLY_EMAIL = os.getenv('RIGHT_TO_REPLY_EMAIL', 'news@rochdaledaily.co.uk')
UK_TZ = ZoneInfo('Europe/London')
SAME_DAY_ONLY = False
SOURCE_DENY_DOMAINS = {'pressreader.com'}
SOURCE_DENY_NAMES = {'pressreader'}
LIVE_SOURCE_NAMES = {'rochdale council service updates', 'tfgm travel alerts', 'northern service updates', 'united utilities incidents', 'environment agency flood-monitoring api'}
FACEBOOK_EVENTS_DISCOVERY_URL = os.getenv('FACEBOOK_EVENTS_DISCOVERY_URL', 'https://www.facebook.com/events/?date_filter_option=ANY_DATE&discover_tab=CUSTOM&location_id=108023932551149').strip()
FACEBOOK_EVENTS_BROWSER_ENABLED = os.getenv('FACEBOOK_EVENTS_BROWSER_ENABLED', 'true').lower() not in {'0', 'false', 'no', 'off'}
FACEBOOK_EVENTS_MAX = int(os.getenv('FACEBOOK_EVENTS_MAX', '18'))
FACEBOOK_EVENTS_BROWSER_TIMEOUT_MS = int(os.getenv('FACEBOOK_EVENTS_BROWSER_TIMEOUT_MS', '30000'))
# Client-side-rendered discovery pages (Rochdale Creates and any other
# JS-built listing) need a real browser: a plain fetch returns the empty
# results container and the source silently yields nothing. Gated like the
# Facebook collector so the frequent runs stay cheap and only the
# browser-enabled run pays for Chromium.
BROWSER_RENDER_ENABLED = os.getenv('BROWSER_RENDER_ENABLED', 'true').lower() not in {'0', 'false', 'no', 'off'}
BROWSER_RENDER_TIMEOUT_MS = int(os.getenv('BROWSER_RENDER_TIMEOUT_MS', '30000'))
FACEBOOK_EVENT_IMAGE_REUSE = os.getenv('FACEBOOK_EVENT_IMAGE_REUSE', 'false').lower() in {'1', 'true', 'yes'}
IMAGE_REUSE_SOURCE_DOMAINS = {item.strip().lower() for item in os.getenv('IMAGE_REUSE_SOURCE_DOMAINS', 'rochdale.gov.uk,gmp.police.uk,manchesterfire.gov.uk,rochdaleafc.co.uk,hornetsrugbyleague.co.uk,tfgm.com,gmca.gov.uk,nationalhighways.co.uk,hopwood.ac.uk,northerncarealliance.nhs.uk,penninecare.nhs.uk,rochvalleyradio.com,actiontogether.org.uk,yourtrustrochdale.co.uk,facebook.com').split(',') if item.strip()}
RSS_SOURCES = [{'name': 'BBC Manchester', 'url': 'https://feeds.bbci.co.uk/news/england/manchester/rss.xml', 'default_area': 'rochdale'}, {'name': 'Manchester Evening News — Rochdale', 'url': 'https://www.manchestereveningnews.co.uk/all-about/rochdale?service=rss', 'section_url': 'https://www.manchestereveningnews.co.uk/all-about/rochdale', 'default_area': 'rochdale', 'rss_only': True, 'publisher_domain': 'manchestereveningnews.co.uk'}, {'name': 'Manchester Evening News — Heywood', 'url': 'https://www.manchestereveningnews.co.uk/all-about/heywood?service=rss', 'section_url': 'https://www.manchestereveningnews.co.uk/all-about/heywood', 'default_area': 'heywood', 'rss_only': True, 'publisher_domain': 'manchestereveningnews.co.uk'}, {'name': 'Manchester Evening News — Middleton', 'url': 'https://www.manchestereveningnews.co.uk/all-about/middleton?service=rss', 'section_url': 'https://www.manchestereveningnews.co.uk/all-about/middleton', 'default_area': 'middleton', 'rss_only': True, 'publisher_domain': 'manchestereveningnews.co.uk'}, {'name': 'Manchester Evening News — Littleborough', 'url': 'https://www.manchestereveningnews.co.uk/all-about/littleborough?service=rss', 'section_url': 'https://www.manchestereveningnews.co.uk/all-about/littleborough', 'default_area': 'littleborough', 'rss_only': True, 'publisher_domain': 'manchestereveningnews.co.uk'}, {'name': 'Roch Valley Radio', 'url': 'https://www.rochvalleyradio.com/rss', 'default_area': 'rochdale'}, {'name': 'Rochdale Times', 'url': 'https://www.rochdaletimes.co.uk/feed/', 'default_area': 'rochdale', 'publisher_domain': 'rochdaletimes.co.uk'}, {'name': 'Falinge Park High School', 'url': 'https://www.falingepark.com/feed/', 'default_area': 'falinge', 'default_category': 'education', 'trusted_local': True}, {'name': 'Rochdale Sixth Form College', 'url': 'https://www.rochdalesfc.ac.uk/rss', 'default_area': 'rochdale', 'default_category': 'education', 'trusted_local': True}, {'name': 'Oulder Hill Leadership Academy', 'url': 'https://www.oulderhillacademy.com/feed/', 'default_area': 'rochdale', 'default_category': 'education', 'trusted_local': True}, {'name': "St Cuthbert's RC High School", 'url': 'https://stcuthberts.com/feed/', 'default_area': 'rochdale', 'default_category': 'education', 'trusted_local': True}, {'name': 'Edgar Wood Academy', 'url': 'https://www.edgarwood.org/rss', 'default_area': 'middleton', 'default_category': 'education', 'trusted_local': True}, {'name': 'Your Trust Rochdale', 'url': 'https://www.yourtrustrochdale.co.uk/feed/', 'default_area': 'rochdale', 'default_category': 'community', 'trusted_local': True}, {'name': 'Rochdale AFC Community Trust', 'url': 'https://www.rochdaleafccommunity.org/feed/', 'default_area': 'rochdale', 'default_category': 'community', 'trusted_local': True}, {'name': 'Action Together', 'url': 'https://www.actiontogether.org.uk/rss.xml', 'default_area': 'rochdale', 'default_category': 'community'}, {'name': 'Rochdale Borough Council RSS', 'url': 'https://www.rochdale.gov.uk/rss/news', 'default_area': 'rochdale', 'trusted_local': True}, {'name': 'Hopwood Hall College', 'url': 'https://www.hopwood.ac.uk/feed/', 'default_area': 'rochdale', 'default_category': 'education', 'trusted_local': True}, {'name': 'Rochdale Town Hall', 'url': 'https://www.rochdaletownhall.co.uk/rss/news', 'default_area': 'rochdale', 'default_category': 'events', 'trusted_local': True}, {'name': 'Greater Manchester Fire and Rescue Service', 'url': 'https://www.manchesterfire.gov.uk/news-events/news/feed/', 'default_area': 'rochdale'}, {'name': 'Greater Manchester Police', 'url': 'https://www.gmp.police.uk/news/greater-manchester/news/GetNewsRss/', 'default_area': 'rochdale', 'default_category': 'crime', 'trusted_local': True}, {'name': 'Rochdale AFC', 'url': 'https://rochdaleafc.co.uk/feed/', 'default_area': 'rochdale', 'default_category': 'sport'}]
# Pages the scraper walks for candidate stories.
#
# "What's Occurrin' Events" was removed on 1 August 2026: it is a ticket box
# office, so every link behind /event-details/ is a listing for sale rather
# than a story.
#
# Rochdale AFC Women and Rochdale AFC Community Trust added 1 August 2026.
# The main Rochdale AFC entry already matches /womens-news/, but only reaches
# what the general news index paginates to; the women's listing surfaces the
# rest. The Community Trust runs WordPress with its posts at the site root
# rather than under /news/, so its link_pattern has to be '/' - that makes it
# the loosest source here, and it leans on the locality and job-post filters
# to reject the fifty-odd navigation pages (Staff, Trustees, Policies,
# Vacancies). Worth watching what it produces on its first few runs.
DISCOVERY_PAGES = [
    {'name': 'Rochdale Times', 'url': 'https://www.rochdaletimes.co.uk/', 'default_area': 'rochdale', 'default_category': 'news', 'link_pattern': '/'},
    {'name': 'Rochdale Borough Council News', 'url': 'https://www.rochdale.gov.uk/news', 'default_area': 'rochdale', 'trusted_local': True, 'link_pattern': '/news/article/'},
    {'name': 'Groundwork Greater Manchester', 'url': 'https://www.groundwork.org.uk/greatermanchester/latest/', 'default_area': 'rochdale', 'link_pattern': '/greatermanchester/latest/'},
    {'name': "Rochdale Creates What's On", 'url': 'https://www.rochdalecreates.co.uk/whats-on', 'default_area': 'rochdale', 'default_category': 'events', 'trusted_local': True, 'render': True, 'link_pattern': '/whats-on/'},
    {'name': 'Rochdale Creates News', 'url': 'https://www.rochdalecreates.co.uk/news', 'default_area': 'rochdale', 'trusted_local': True, 'render': True, 'link_pattern': '/news/'},
    {'name': "What's Occurrin' Events", 'url': 'https://www.whatsoccurrinevents.co.uk/ticket-box-office', 'default_area': 'rochdale', 'default_category': 'events', 'link_pattern': '/event-details/'},
    {'name': 'Rochdale Council Events', 'url': 'https://www.rochdale.gov.uk/events', 'default_area': 'rochdale', 'link_pattern': '/events/event/'},
    {'name': 'Rochdale Council Your Events', 'url': 'https://www.rochdale.gov.uk/yourevents', 'default_area': 'rochdale', 'link_pattern': '/events/|/directory-record/'},
    {'name': 'Rochdale Development Agency', 'url': 'https://investinrochdale.co.uk/news', 'default_area': 'rochdale', 'link_pattern': '/news/'},
    {'name': 'Visit Rochdale', 'url': 'https://www.visitrochdale.com/whats-on', 'default_area': 'rochdale', 'link_pattern': '/whats-on/'},
    {'name': 'Rochdale Town Hall Events', 'url': 'https://www.rochdaletownhall.co.uk/events?page=1', 'default_area': 'rochdale', 'link_pattern': '/events/event/'},
    {'name': 'Roch Valley Radio Local News', 'url': 'https://www.rochvalleyradio.com/', 'default_area': 'rochdale', 'default_category': 'news', 'trusted_local': True, 'link_pattern': '/news-features/'},
    {'name': 'Greater Manchester Fire and Rescue Service', 'url': 'https://www.manchesterfire.gov.uk/news-events/news/', 'default_area': 'rochdale', 'link_pattern': '/news'},
    {'name': 'TfGM Newsroom', 'url': 'https://news.tfgm.com/', 'default_area': 'rochdale', 'link_pattern': '/press-releases/'},
    {'name': 'TfGM Travel Alerts', 'url': 'https://tfgm.com/travel-updates/travel-alerts', 'default_area': 'rochdale', 'link_pattern': '/travel-updates/'},
    {'name': 'Northern News', 'url': 'https://media.northernrailway.co.uk/news/', 'default_area': 'rochdale', 'link_pattern': '/news/'},
    {'name': 'National Highways North West', 'url': 'https://nationalhighways.co.uk/our-roads/north-west/north-west-maintenance-schemes/', 'default_area': 'rochdale', 'link_pattern': '/'},
    {'name': 'United Utilities Incidents', 'url': 'https://www.unitedutilities.com/emergencies/up-my-street/', 'default_area': 'rochdale', 'link_pattern': '/emergencies/|/incident/'},
    {'name': 'GMCA News', 'url': 'https://www.greatermanchester-ca.gov.uk/news/', 'default_area': 'rochdale', 'link_pattern': '/news/'},
    {'name': 'BBC Manchester', 'url': 'https://www.bbc.co.uk/news/england/manchester', 'default_area': 'rochdale', 'link_pattern': '/news/articles/'},
    {'name': 'About Manchester', 'url': 'https://aboutmanchester.co.uk/?s=Rochdale', 'default_area': 'rochdale', 'link_pattern': '/'},
    {'name': 'Rochdale Boroughwide Housing', 'url': 'https://www.rbh.org.uk/news/', 'default_area': 'rochdale', 'default_category': 'community', 'trusted_local': True, 'link_pattern': '/news/rbh-news/[^/?]+'},
    {'name': 'Healthwatch Rochdale', 'url': 'https://www.healthwatchrochdale.org.uk/news-and-reports', 'default_area': 'rochdale', 'default_category': 'health', 'link_pattern': '/(?:news|report|response|blog)/[0-9]{4}-[0-9]{2}-[0-9]{2}/'},
    # Heading links keep navigation out of these HTML alternatives to RSS.
    # Regional sources still require explicit borough evidence per article.
    {'name': 'Action Together Rochdale Articles', 'url': 'https://www.actiontogether.org.uk/rochdale-news', 'default_area': 'rochdale', 'default_category': 'community', 'require_locality_text': True, 'link_pattern': '/[^/?]+', 'link_selector': 'h2 a[href], h3 a[href]'},
    {'name': 'Your Trust Rochdale Articles', 'url': 'https://www.yourtrustrochdale.co.uk/news/', 'default_area': 'rochdale', 'default_category': 'community', 'trusted_local': True, 'link_pattern': '/(?:news|culture|community|uncategorised)/[^/?]+', 'link_selector': 'h2 a[href], h3 a[href]'},
    {'name': 'Greater Manchester Police News Pages', 'url': 'https://www.gmp.police.uk/news/news-search/', 'default_area': 'rochdale', 'default_category': 'crime', 'link_pattern': '/news/greater-manchester/news/(?:news|appeals)/[0-9]{4}/'},
    {'name': 'Rochdale Riverside News', 'url': 'https://rochdaleriverside.com/news/', 'default_area': 'rochdale', 'default_category': 'business', 'trusted_local': True, 'link_pattern': '/news/'},
    {'name': 'The Independent — Rochdale', 'url': 'https://www.independent.co.uk/topic/rochdale', 'default_area': 'rochdale', 'default_category': 'news', 'link_pattern': '/news/|/topic/rochdale'},
    {'name': 'Rochdale Council Webcasts', 'url': 'https://rochdale.public-i.tv/core/data/21235/archived/1/future/1/agenda/1/enctag/Council', 'default_area': 'rochdale', 'default_category': 'politics', 'trusted_local': True, 'link_pattern': '/core/portal/|/core/data/'},
    {'name': 'Rochdale Valiant', 'url': 'https://www.rochdalevaliant.uk/', 'default_area': 'rochdale', 'default_category': 'news', 'trusted_local': True, 'link_pattern': '/'},
    {'name': 'Northern Care Alliance Rochdale', 'url': 'https://www.northerncarealliance.nhs.uk/news/rochdale-news', 'default_area': 'rochdale', 'default_category': 'health', 'require_locality_text': True, 'link_pattern': '/nca-news/[^/?]*-'},
    {'name': 'Northern Care Alliance News', 'url': 'https://www.northerncarealliance.nhs.uk/news/nca-news', 'default_area': 'rochdale', 'default_category': 'health', 'require_locality_text': True, 'link_pattern': '/nca-news/[^/?]*-'},
    {'name': 'Pennine Care NHS', 'url': 'https://www.penninecare.nhs.uk/about-us/latest-news', 'default_area': 'rochdale', 'default_category': 'health', 'link_pattern': '/latest-news/|/news/'},
    {'name': 'Wardle Academy', 'url': 'https://www.wchs.co/topic/news-and-events', 'default_area': 'wardle', 'default_category': 'education', 'trusted_local': True, 'link_pattern': '/topic/news-and-events|/news/'},
    {'name': 'Rochdale AFC', 'url': 'https://rochdaleafc.co.uk/news/', 'default_area': 'rochdale', 'default_category': 'sport', 'link_pattern': '/club-news/|/first-team-news/|/match-report|/match-preview|/interview|/ticket-news/|/academy|/community|/womens-news/|/youth'},
    {'name': 'Rochdale Hornets', 'url': 'https://www.hornetsrugbyleague.co.uk/news', 'default_area': 'rochdale', 'default_category': 'sport', 'link_pattern': '/article/'},
    {'name': 'Rochdale AFC Women', 'url': 'https://rochdaleafc.co.uk/rochdale-afc-women-news/', 'default_area': 'rochdale', 'default_category': 'sport', 'link_pattern': '/womens-news/|/club-news/|/match-report|/match-preview|/interview'},
]
# Live pages whose text is genuinely event-driven: a service alert exists
# because something happened. Traffic Update and the Met Office forecast were
# removed on 31 July 2026 because their pages carry state, not events. With
# nothing happening the scrape still returned page furniture - map legends,
# advice to check before setting out, notes about nearby speed cameras - and
# the rewriter turned that into articles naming no road, no time and no
# incident. Both topics have their own panel on the site: traffic through the
# /api/traffic Function, weather through the forecast panel. Neither belongs
# in the story feed.
LIVE_PAGE_SOURCES = [
    {'name': 'Bee Network live travel alerts', 'url': 'https://tfgm.com/travel-updates/travel-alerts?ContensisTextOnly=true', 'category': 'transport', 'default_area': 'rochdale'},
]
AGGREGATOR_PAGES = [{'name': 'NewsNow — Rochdale', 'url': 'https://www.newsnow.co.uk/h/UK/England/Greater+Manchester/Rochdale', 'default_area': 'rochdale', 'default_category': 'news', 'max_links': 30}, {'name': 'Ground News — Rochdale', 'url': 'https://ground.news/interest/rochdale', 'default_area': 'rochdale', 'default_category': 'news', 'max_links': 30}]
DISCOVERY_LISTING_OVERRIDES = {'Groundwork Greater Manchester': ['https://www.groundwork.org.uk/greatermanchester/latest/', 'https://www.groundwork.org.uk/greatermanchester/latest/?query-6-page=2'], 'Rochdale Borough Council News': ['https://www.rochdale.gov.uk/news', 'https://www.rochdale.gov.uk/news?page=2', 'https://www.rochdale.gov.uk/news?page=3'], 'Rochdale Council Events': ['https://www.rochdale.gov.uk/events?page=1', 'https://www.rochdale.gov.uk/events?page=2', 'https://www.rochdale.gov.uk/events?page=3'], 'Rochdale Town Hall Events': ['https://www.rochdaletownhall.co.uk/events?page=1', 'https://www.rochdaletownhall.co.uk/events?page=2', 'https://www.rochdaletownhall.co.uk/events?page=3'], 'Roch Valley Radio Local News': ['https://www.rochvalleyradio.com/news/local-news/', 'https://www.rochvalleyradio.com/news/local-news/?page=2', 'https://www.rochvalleyradio.com/news/local-news/?page=3']}
SEARCH_QUERY_SPECS = build_search_query_specs(GOOGLE_SEARCH_QUERY_LIMIT)
SEARCH_GROUPS = [spec.query for spec in SEARCH_QUERY_SPECS]
# Full alternating rotation (both halves); set by run_fast_local_pipeline.
SEARCH_PLAN_ROTATION: list = []
FACEBOOK_GRAPH_VERSION = os.getenv('FACEBOOK_GRAPH_VERSION', 'v22.0')
FACEBOOK_PAGE_ACCESS_TOKEN = os.getenv('FACEBOOK_PAGE_ACCESS_TOKEN', '').strip()
FACEBOOK_COMMENTS_ENABLED = os.getenv('FACEBOOK_COMMENTS_ENABLED', 'true').lower() not in {'0', 'false', 'no'}
X_BEARER_TOKEN = os.getenv('X_BEARER_TOKEN', '').strip()
X_API_BASE = os.getenv('X_API_BASE', 'https://api.x.com/2').rstrip('/')
X_RECENT_SEARCH_MAX = max(10, min(100, int(os.getenv('X_RECENT_SEARCH_MAX', '100'))))
SOCIAL_CONTEXT_ENABLED = os.getenv('SOCIAL_CONTEXT_ENABLED', 'true').lower() not in {'0', 'false', 'no'}
SOCIAL_MIN_PUBLIC_REACTIONS = max(3, int(os.getenv('SOCIAL_MIN_PUBLIC_REACTIONS', '3')))
SOCIAL_MAX_PUBLIC_REACTIONS = max(SOCIAL_MIN_PUBLIC_REACTIONS, int(os.getenv('SOCIAL_MAX_PUBLIC_REACTIONS', '12')))
SOCIAL_MAX_OFFICIAL_UPDATES = max(1, int(os.getenv('SOCIAL_MAX_OFFICIAL_UPDATES', '4')))
OFFICIAL_X_HANDLES = {'gmprochdale': 'Rochdale Police (GMP)', 'gmpolice': 'Greater Manchester Police', 'highwaysnwest': 'National Highways North West'}
OFFICIAL_X_PROFILE_URLS = {'gmprochdale': 'https://x.com/GMPRochdale', 'highwaysnwest': 'https://x.com/HighwaysNWEST'}
try:
    extra_x_handles = json.loads(os.getenv('OFFICIAL_X_HANDLES_JSON', '{}'))
    if isinstance(extra_x_handles, dict):
        OFFICIAL_X_HANDLES.update({str(handle).lstrip('@').lower(): str(name) for handle, name in extra_x_handles.items() if str(handle).strip() and str(name).strip()})
except json.JSONDecodeError:
    pass
X_SEARCH_QUERIES = ['(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey OR Wardle OR Norden OR Castleton OR Kirkholt OR Spotland OR Falinge OR Deeplish) lang:en -is:retweet', '(from:GMPRochdale OR from:gmpolice) lang:en -is:retweet', '(to:GMPRochdale OR @GMPRochdale) lang:en -is:retweet', 'from:HighwaysNWEST ("M62 J19" OR "M62 J20" OR "M62 J21" OR "M62 junction 19" OR "M62 junction 20" OR "M62 junction 21" OR "A627(M)" OR Rochdale OR Heywood OR Milnrow OR Middleton OR Littleborough) lang:en -is:retweet']
try:
    extra_x_queries = json.loads(os.getenv('X_SEARCH_QUERIES_JSON', '[]'))
    if isinstance(extra_x_queries, list):
        X_SEARCH_QUERIES.extend((str(query) for query in extra_x_queries if str(query).strip()))
except json.JSONDecodeError:
    pass
PUBLIC_FACEBOOK_PAGES = [{'name': 'Rochdale Police - GMP Facebook', 'handle': 'GMPRochdale', 'url': 'https://www.facebook.com/GMPRochdale', 'default_area': 'rochdale', 'official': True}, {'name': 'Roch Valley Radio Facebook', 'handle': 'rochvalleyradio', 'url': 'https://www.facebook.com/rochvalleyradio', 'default_area': 'rochdale'}, {'name': 'Rochdale Borough Council Facebook', 'handle': 'rochdalecouncil', 'url': 'https://www.facebook.com/rochdalecouncil', 'default_area': 'rochdale'}, {'name': 'Bee Network Facebook', 'handle': 'beenetworkgm', 'url': 'https://www.facebook.com/beenetworkgm', 'default_area': 'rochdale'}, {'name': 'Rochdale Sixth Form College Facebook', 'handle': 'rochdalesfc', 'url': 'https://www.facebook.com/rochdalesfc', 'default_area': 'rochdale'}, {'name': 'My Rochdale News Facebook', 'handle': 'MyRochdaleNews', 'url': 'https://www.facebook.com/MyRochdaleNews/', 'default_area': 'rochdale', 'official': False, 'publish_as_source': True, 'trusted_local': True}]
try:
    extra_facebook_pages = json.loads(os.getenv('FACEBOOK_PAGES_JSON', '[]'))
    if isinstance(extra_facebook_pages, list):
        PUBLIC_FACEBOOK_PAGES.extend((page for page in extra_facebook_pages if isinstance(page, dict) and page.get('handle') and page.get('name')))
except json.JSONDecodeError:
    pass
LOCAL_TERMS = {'rochdale', 'rochdale town centre', 'heywood', 'middleton', 'littleborough', 'milnrow', 'newhey', 'norden', 'bamford', 'kirkholt', 'shawclough', 'healey', 'whitworth', 'wardle', 'smithy bridge', 'castleton', 'spotland', 'falinge', 'balderstone', 'deeplish', 'smallbridge', 'firgrove', 'syke', 'cutgate', 'darnhill', 'hopwood', 'alkrington', 'boarshaw', 'belfield', 'wardleworth', 'sudden', 'buersil', 'cloverhall', 'lowerplace', 'meanwood', 'mandale park', 'summit', 'hollingworth lake', 'slattocks', 'birch', 'caldershaw'}
AREA_KEYWORDS = {'darnhill': {'darnhill'}, 'hopwood': {'hopwood'}, 'alkrington': {'alkrington'}, 'boarshaw': {'boarshaw'}, 'newhey': {'newhey'}, 'smithy_bridge': {'smithy bridge'}, 'wardle': {'wardle'}, 'smallbridge': {'smallbridge'}, 'norden': {'norden'}, 'bamford': {'bamford'}, 'cutgate': {'cutgate', 'caldershaw'}, 'kirkholt': {'kirkholt'}, 'castleton': {'castleton'}, 'spotland': {'spotland'}, 'falinge': {'falinge'}, 'deeplish': {'deeplish'}, 'balderstone': {'balderstone'}, 'firgrove': {'firgrove'}, 'shawclough': {'shawclough'}, 'healey': {'healey'}, 'syke': {'syke'}, 'wardleworth': {'wardleworth'}, 'sudden': {'sudden'}, 'lowerplace': {'lowerplace'}, 'meanwood': {'meanwood'}, 'littleborough': {'littleborough', 'hollingworth lake', 'summit'}, 'milnrow': {'milnrow', 'slattocks'}, 'heywood': {'heywood'}, 'middleton': {'middleton'}, 'whitworth': {'whitworth'}, 'rochdale': {'rochdale', 'rochdale town centre', 'town centre'}}
AMBIGUOUS_LOCAL_TERMS = {'middleton', 'healey', 'wardle', 'bamford', 'norden', 'hopwood', 'birch', 'summit', 'syke'}
UNAMBIGUOUS_LOCAL_TERMS = LOCAL_TERMS - AMBIGUOUS_LOCAL_TERMS
TRUSTED_LOCAL_SOURCE_PREFIXES = ('Rochdale Borough Council', 'Rochdale Council', 'Rochdale AFC', 'Rochdale Hornets', 'Rochdale Development Agency', 'Rochdale Town Hall', 'Rochdale Police', 'Action Together Rochdale', 'Your Trust Rochdale', 'Visit Rochdale', 'Northern Care Alliance Rochdale', 'Hopwood Hall College', 'Rochdale Sixth Form College', 'Facebook Events — Rochdale')
PLACE_CONTEXT_SUFFIXES = ('town', 'town centre', 'area', 'ward', 'estate', 'village', 'residents', 'community', 'council', 'borough', 'school', 'college', 'library', 'road', 'street', 'lane', 'avenue', 'park', 'station', 'market', 'police', 'fire station', 'hospital', 'clinic', 'businesses', 'shops', 'pub', 'events', 'traffic', 'services', 'neighbourhood')
PLACE_CONTEXT_PREFIXES = ('in', 'at', 'near', 'around', 'across', 'from', 'within', 'throughout', 'towards', 'toward', 'outside', 'serving', 'based in', 'located in', 'residents of', 'people in', 'businesses in', 'schools in', 'school in', 'police in', 'firefighters in', 'travelling to', 'roads in')
CATEGORY_KEYWORDS = {'crime': {'arrest', 'arrested', 'police', 'officer', 'officers', 'charged', 'charge', 'court', 'magistrates', 'crown court', 'burglary', 'robbery', 'assault', 'stabbing', 'shooting', 'theft', 'fraud', 'wanted', 'jailed', 'murder', 'manslaughter', 'grooming', 'convicted', 'sentenced', 'sentencing', 'warrant', 'raid', 'seized', 'drugs', 'cannabis farm', 'appeal for information', 'appeal for witnesses', 'anti-social behaviour', 'criminal behaviour order', 'public order', 'deported', 'deportation', 'parole', 'released from prison'}, 'traffic': {'traffic', 'roadworks', 'road work', 'road closure', 'road closed', 'collision', 'crash', 'm62', 'a627', 'junction', 'lane closure', 'lane closed', 'carriageway', 'diversion', 'congestion', 'temporary traffic lights', 'motorway incident'}, 'transport': {'bus', 'train', 'tram', 'metrolink', 'bee network', 'station', 'timetable', 'public transport'}, 'politics': {'councillor', 'council budget', 'council tax', 'election', 'cabinet', 'mayor', 'resigns', 'resignation', 'steps down', 'stands down', 'quits', 'mp '}, 'education': {'school', 'college', 'university', 'ofsted', 'teacher', 'pupil', 'student', 'education'}, 'sport': {'football', 'rochdale afc', 'hornets', 'dale', 'match', 'fixture', 'league', 'rugby', 'cricket', 'boxing'}, 'events': {'festival', 'concert', 'event', 'fair', 'market', 'open day', 'exhibition', 'gig', 'performance', 'parade'}, 'business': {'business', 'shop', 'restaurant', 'pub', 'company', 'investment', 'opening', 'closure'}, 'community': {'community', 'charity', 'fundraiser', 'volunteer', 'library', 'support group', 'appeal'}, 'health': {'nhs', 'hospital', 'health', 'doctor', 'gp', 'clinic', 'care service', 'mental health'}, 'environment': {'flood', 'weather', 'environment', 'recycling', 'litter', 'climate', 'wildlife', 'park'}}
CHILD_MENTION_PATTERN = '\\b(child|children|minor|youth|under[- ]?18|schoolgirl|schoolboy)\\b'
SENSITIVE_PATTERNS = ['\\b(rape|sexual assault|sexual offence|sexual abuse)\\b', '\\b(child sexual abuse|child grooming|child victim|minor victim)\\b']
SAFEGUARDING_CONTEXT_PATTERN = '\\b(alleged|allegedly|accused|suspect|suspected|charged|arrested|court|trial|jury|inquest|coroner|murder|manslaughter|rape|sexual|assault|abuse|grooming|stabbing|death|died|killed|suicide|self-harm|domestic abuse|domestic violence|missing|kidnap|neglect|safeguarding)\\b'
# Four live articles proved the classified/advert net had holes: a used-car
# listing ("available in Rochdale for £10,495", via Autouncle), a Tes
# job-search NO-RESULTS template ("No ... Jobs Found in Rochdale"), a
# service-directory page ("Breakdown Recovery Services Available in Heywood")
# and a US house-rental listing. All arrived through Google News queries, so
# source denylisting alone cannot cover the long tail of SEO publishers; the
# template LANGUAGE is the cheap early signal, and the editorial gate in
# editorial_upgrade.py is the semantic defence behind it. Deliberately NOT
# matched: "new warehouse to create 500 jobs" (jobs as news), "tickets on
# sale from £15" (price lacks a thousands separator), "£10,495,000
# investment" (no sale verb within 70 chars before the price).
DROP_PATTERNS = ['\\b(?:opinion|comment|column|editorial)\\b', '\\bfor sale\\b|\\bfor rent\\b|\\broom to let\\b', '\\brecommendations please\\b|\\bdoes anyone know\\b|\\bgetting rid of\\b', '\\b(?:sought|seeks|seeking|requested|requesting|request for|asked for|asking for|looking for|invites?|inviting)\\b[^.]{0,70}\\brecommendations?\\b', '\\brecommendations?\\b[^.]{0,50}\\b(?:sought|requested|invited|wanted|welcome)\\b', '\\binviting (?:community |local )?(?:suggestions|recommendations|responses)\\b', '\\b(?:residents|locals|users|members)\\b[^.]{0,40}\\b(?:are )?(?:seeking|discussing|discuss)\\b[^.]{0,50}\\brecommendations?\\b', '\\b(?:a|one|another) (?:facebook|instagram|twitter|x|tiktok|linkedin|reddit) (?:user|member|poster)\\b', '\\bfollowing (?:a )?discussions? on social media\\b', "\\bno [a-z][a-z\\s,'-]{0,70}jobs? (?:found|available|listed)\\b", '\\bjobs? (?:found|matching|listed) in\\b', '\\b(?:available|on sale|for sale|priced)\\b[^.]{0,70}£\\s?\\d{1,3}(?:,\\d{3})+', '\\bservices? available in\\b', '\\b(?:house|home|flat|apartment|property|room) (?:rental|to let|for rent|to rent)\\b|\\brental available\\b', '\\bproperty auction\\b|\\bauction (?:scheduled|to be held)\\b|\\b(?:goes?|going) under the hammer\\b|\\bguide price\\b', '\\b(?:information|info|data)\\b[^.]{0,40}\\b[a-z]{1,2}\\d[a-z\\d]?\\s*\\d[a-z]{2}\\b|\\bpostcode\\s+[a-z]{1,2}\\d']
PLACEHOLDER_PATTERNS = ['\\[(?:insert|relevant|contact|date|number|details|link)[^\\]]*\\]', '\\babout this article\\b.*$', '\\brelated topics\\b.*$', '#rochdalenews|#greatermanchester', '\\bfact-checked local journalism\\b']
# The canonical category vocabulary. This was previously
# CATEGORY_STOCK_IMAGES, a map of category -> assets/img/stock_<cat>.jpg,
# which served two unrelated purposes: the list of valid categories, and a
# flat per-category placeholder image. The placeholder was the second card
# style on the site - a static illustration bypassing compose_story_card,
# from a generator that no longer exists. The images were removed on
# 1 August 2026; only the vocabulary remains.
PUBLISHED_CATEGORIES = ['news', 'crime', 'traffic', 'transport', 'politics', 'education', 'sport', 'events', 'business', 'community', 'health', 'environment']
# ARTICLE_SCHEMA carries the editorial gate (see EDITORIAL_GATE_INSTRUCTIONS
# in editorial_upgrade.py). Strict json_schema means the model MUST answer
# both gate questions on every draft; the pipeline then applies a
# deterministic veto: content_class != 'news_report' is never published
# (adverts, classifieds, job/recruitment pages, search-results and "no
# results found" templates, directory pages, marketing copy), and
# is_about_rochdale_borough == false is never published (Middleton in
# Idaho/Wisconsin/Leeds and every other namesake, without maintaining a
# counter-term list per impostor town).
ARTICLE_SCHEMA = {'name': 'rochdale_daily_article', 'strict': True, 'schema': {'type': 'object', 'additionalProperties': False, 'properties': {'publishable': {'type': 'boolean'}, 'content_class': {'type': 'string', 'enum': ['news_report', 'advert_or_listing', 'job_or_recruitment', 'search_results_or_index_page', 'directory_or_services_page', 'press_release_marketing', 'other_non_news']}, 'is_about_rochdale_borough': {'type': 'boolean'}, 'title': {'type': 'string'}, 'excerpt': {'type': 'string'}, 'paragraphs': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 4, 'maxItems': 12}, 'category': {'type': 'string', 'enum': list(PUBLISHED_CATEGORIES)}, 'area': {'type': 'string', 'enum': list(AREA_KEYWORDS)}, 'legal_disclaimer': {'type': 'string'}, 'right_to_reply': {'type': 'string'}, 'community_reaction': {'type': 'string'}, 'social_headline': {'type': 'string'}, 'social_context_used': {'type': 'boolean'}, 'reason': {'type': 'string'}, 'useful_links': {'type': 'array', 'maxItems': 4, 'items': {'type': 'object', 'additionalProperties': False, 'properties': {'label': {'type': 'string'}, 'url': {'type': 'string'}}, 'required': ['label', 'url']}}, 'local_impact': local_impact.SCHEMA_PROPERTY}, 'required': ['publishable', 'content_class', 'is_about_rochdale_borough', 'title', 'excerpt', 'paragraphs', 'category', 'area', 'legal_disclaimer', 'right_to_reply', 'community_reaction', 'social_headline', 'social_context_used', 'reason', 'useful_links', 'local_impact']}}
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', handlers=[logging.FileHandler(LOG_FILE, encoding='utf-8'), logging.StreamHandler()])
log = logging.getLogger('rochdale_daily')
SESSION = requests.Session()
SESSION.headers.update({'User-Agent': 'RochdaleDaily/3.2 (+https://rochdaledaily.co.uk; contact: news@rochdaledaily.co.uk)', 'Accept-Language': 'en-GB,en;q=0.9'})
HTTP_RETRY = Retry(total=2, connect=2, read=1, backoff_factor=0.35, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=frozenset({'GET', 'HEAD'}), raise_on_status=False)
HTTP_ADAPTER = HTTPAdapter(pool_connections=max(16, HTTP_POOL_CONNECTIONS), pool_maxsize=max(16, HTTP_POOL_MAXSIZE), max_retries=HTTP_RETRY, pool_block=True)
SESSION.mount('https://', HTTP_ADAPTER)
SESSION.mount('http://', HTTP_ADAPTER)
# GMP, Rochdale AFC, the AFC Community Trust and Falinge Park answer GitHub's
# IPs with 403; their pages go via the rd-relay Worker when feed_proxy.json
# names one (clean_ip_fetch.py). Off, and unchanged, while base_url is empty.
try:
    import clean_ip_fetch
    CLEAN_IP_CONFIG = clean_ip_fetch.install(
        SESSION, pool_connections=max(16, HTTP_POOL_CONNECTIONS), pool_maxsize=max(16, HTTP_POOL_MAXSIZE),
        max_retries=HTTP_RETRY, pool_block=True)
except Exception as _relay_error:  # a half-landed upload must not stop the paper
    clean_ip_fetch = None
    CLEAN_IP_CONFIG = {'base_url': '', 'hosts': []}
    logging.getLogger('rochdale_daily').warning('Clean-IP relay unavailable: %s', _relay_error)
ROBOTS_CACHE: dict[str, urllib.robotparser.RobotFileParser] = {}
ROBOTS_DENIED_URLS: list[str] = []
ROBOTS_DENIED_SEEN: set[str] = set()

# Domain-level timeout circuit breaker. A single unresponsive publisher
# (e.g. a slow venues page) can otherwise tie up several of the discovery
# thread pool's workers at once, each burning a full retry sequence (up to
# connect+read retries x REQUEST_TIMEOUT seconds) on the same dead domain,
# starving every other source of worker time for the rest of the run. Once
# a domain has timed out this many times in a single run, further fetches
# to it are skipped immediately rather than retried.
SLOW_DOMAIN_FAILURE_THRESHOLD = max(1, int(os.getenv('SLOW_DOMAIN_FAILURE_THRESHOLD', '3')))
SLOW_DOMAIN_FAILURES: dict[str, int] = {}

# The breaker above only lasted for one run, so every dead host was rediscovered
# from scratch every hour: three connection attempts at REQUEST_TIMEOUT seconds
# each, on a domain already known to be gone. Across a handful of such hosts
# that is minutes per run, which is what pushed the pipeline past its timeout.
#
# Benching is remembered on disk instead, and expires, so a host that comes back
# is retried a day later rather than never.
SLOW_DOMAIN_FILE = Path('slow_domains.json')
SLOW_DOMAIN_BENCH_HOURS = max(1, int(os.getenv('SLOW_DOMAIN_BENCH_HOURS', '24')))

# Genuine borough sources must not disappear for half a day after one transient
# CDN/network failure. Keep short, bounded retries without removing the breaker.
PRIORITY_LOCAL_SOURCE_DOMAINS = {
    'rochvalleyradio.com', 'rochdaletimes.co.uk', 'manchestereveningnews.co.uk',
    'rochdaleafc.co.uk', 'rochdale.gov.uk',
    'rochdalehornets.co.uk', 'hornetsrugbyleague.co.uk',
    'actiontogether.org.uk', 'yourtrustrochdale.co.uk',
    'visitrochdale.com', 'rochdaleafccommunity.org',
}


# Newsroom discovery priority: these three publishers are never persistently
# benched because of a transient connection failure. Each run still has the
# bounded circuit breaker and honours robots.txt / remote access restrictions.
ALWAYS_DISCOVER_NEWS_DOMAINS = frozenset({
    'rochvalleyradio.com', 'manchestereveningnews.co.uk', 'rochdaletimes.co.uk',
})


def _always_discover_news_domain(domain: str) -> bool:
    host = str(domain or '').lower().removeprefix('www.')
    return any(host == item or host.endswith('.' + item) for item in ALWAYS_DISCOVER_NEWS_DOMAINS)


def _priority_local_domain(domain: str) -> bool:
    return any(domain == item or domain.endswith('.' + item) for item in PRIORITY_LOCAL_SOURCE_DOMAINS)


def _domain_failure_threshold(domain: str) -> int:
    return max(2, SLOW_DOMAIN_FAILURE_THRESHOLD) if _priority_local_domain(domain) else SLOW_DOMAIN_FAILURE_THRESHOLD


def _domain_bench_hours(domain: str) -> int:
    return min(2, SLOW_DOMAIN_BENCH_HOURS) if _priority_local_domain(domain) else SLOW_DOMAIN_BENCH_HOURS


def load_benched_domains() -> dict[str, str]:
    """Domains benched by an earlier run and not yet due for a retry."""
    try:
        raw = json.loads(SLOW_DOMAIN_FILE.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    now = utc_now()
    still: dict[str, str] = {}
    for domain, benched_at in raw.items():
        if _always_discover_news_domain(domain):
            continue
        try:
            when = datetime.fromisoformat(str(benched_at).replace('Z', '+00:00'))
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if (now - when).total_seconds() < _domain_bench_hours(domain) * 3600:
            still[domain] = benched_at
    return still


def save_benched_domains(previous: dict[str, str]) -> None:
    """Record every domain that tripped the breaker, keeping earlier benches."""
    benched = {domain: when for domain, when in previous.items() if not _always_discover_news_domain(domain)}
    stamp = iso_utc(utc_now())
    for domain, failures in SLOW_DOMAIN_FAILURES.items():
        if not _always_discover_news_domain(domain) and failures >= _domain_failure_threshold(domain):
            benched.setdefault(domain, stamp)
    try:
        write_json_atomic(SLOW_DOMAIN_FILE, benched)
    except Exception as exc:  # noqa: BLE001 - never fail a run over bookkeeping
        log.warning('Could not record benched domains: %s', exc)


BENCHED_DOMAINS: dict[str, str] = {}
SLOW_DOMAIN_SKIPPED_LOGGED: set[str] = set()

@dataclass
class Candidate:
    source_name: str
    source_url: str
    source_title: str
    source_summary: str
    source_published_at: str
    area: str
    category: str
    image_candidate_url: str = ''
    source_body_excerpt: str = ''
    event_start_at: str = ''
    event_end_at: str = ''
    event_location: str = ''
    source_kind: str = 'article'
    # For trusted structured-data sources (e.g. the FSA food-hygiene roundup)
    # whose prose is generated deterministically from published facts and must
    # be published verbatim, never sent through the AI rewrite. Absent for every
    # normal source. When present it is {'title','excerpt','paragraphs'}.
    deterministic_draft: dict | None = None
    related_sources: list[dict[str, str]] = field(default_factory=list)
    social_context: list[dict[str, Any]] = field(default_factory=list)
    story_key: str = ''
    discovery_query_label: str = ''
    searched_location_slug: str = ''
    searched_location_name: str = ''
    publisher_home_url: str = ''
    google_news_url: str = ''
    # Set only for stories the editor has ruled must be covered (the MEN
    # MyRochdale newsletter). Such a candidate skips the selection cap and the
    # locality/age filters; every rewrite, copyright and legal gate still runs.
    must_cover_source: str = ''
    newsletter_headline: str = ''

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or '').lower()
    return host[4:] if host.startswith('www.') else host

# Hosts whose pages only ever expose their own chrome (the Google News
# newspaper logo, social sprites) via og:image. Fetching one of these for a
# story picture caches Google/social branding and, worse, credits it to the
# real publisher named in the RSS <source> element. An unresolved
# news.google.com wrapper is never a picture source; it falls back to clean
# category artwork until resolve_google_news_sources.py recovers the publisher.
DISALLOWED_IMAGE_SOURCE_HOSTS = {
    'news.google.com', 'google.com', 'google.co.uk',
    'facebook.com', 'm.facebook.com', 'x.com', 'twitter.com',
    'tiktok.com', 'instagram.com', 'reddit.com', 'old.reddit.com',
    'youtube.com', 'youtu.be',
}
DISALLOWED_IMAGE_SOURCE_SUFFIXES = (
    'facebook.com', 'instagram.com', 'tiktok.com', 'reddit.com',
    'google.com', 'google.co.uk',
)
# Image-*hosting* domains that only serve Google/consent chrome.
DISALLOWED_IMAGE_HOST_SUFFIXES = (
    'google.com', 'google.co.uk', 'googleusercontent.com', 'gstatic.com',
)

def is_disallowed_image_source(url: str) -> bool:
    """True for a page whose og:image is its own chrome, not a story photo."""
    host = domain_of(url)
    if not host:
        return False
    if host in DISALLOWED_IMAGE_SOURCE_HOSTS:
        return True
    return any(host.endswith('.' + suffix) for suffix in DISALLOWED_IMAGE_SOURCE_SUFFIXES)

def is_disallowed_image_host(url: str) -> bool:
    """True for an image URL served from Google/consent infrastructure."""
    host = domain_of(url)
    if not host:
        return False
    return any(
        host == suffix or host.endswith('.' + suffix)
        for suffix in DISALLOWED_IMAGE_HOST_SUFFIXES
    )

def is_current_uk_day(value: datetime | None) -> bool:
    return bool(value) and value.astimezone(UK_TZ).date() == utc_now().astimezone(UK_TZ).date()

def event_is_current_or_future(value: datetime | None) -> bool:
    if value is None:
        return False
    return utc_now() - timedelta(hours=12) <= value <= utc_now() + timedelta(days=550)

def canonicalise_url(url: str) -> str:
    parsed = urlparse(url)
    query_parts = []
    for part in parsed.query.split('&'):
        low = part.lower()
        if part and (not low.startswith(('utm_', 'at_medium=', 'at_campaign=', 'fbclid=', 'gclid='))):
            query_parts.append(part)
    return urlunparse((parsed.scheme or 'https', parsed.netloc.lower(), parsed.path, '', '&'.join(query_parts), ''))

def stable_id(url: str) -> str:
    return hashlib.sha256(canonicalise_url(url).encode('utf-8')).hexdigest()[:18]

def normalise_ws(value: Any) -> str:
    return re.sub('\\s+', ' ', str(value or '')).strip()

def strip_markdown(value: Any) -> str:
    text = str(value or '')
    text = re.sub('!\\[([^\\]]*)\\]\\([^)]+\\)', '\\1', text)
    text = re.sub('\\[([^\\]]+)\\]\\([^)]+\\)', '\\1', text)
    text = re.sub('^\\s{0,3}#{1,6}\\s*', '', text, flags=re.MULTILINE)
    text = re.sub('(\\*\\*|__)(.*?)\\1', '\\2', text, flags=re.DOTALL)
    text = re.sub('(?<!\\*)\\*([^*\\n]+)\\*(?!\\*)', '\\1', text)
    text = re.sub('(?<!_)_([^_\\n]+)_(?!_)', '\\1', text)
    text = re.sub('`{1,3}([^`]+)`{1,3}', '\\1', text)
    text = re.sub('^\\s*[-*+]\\s+', '', text, flags=re.MULTILINE)
    for pattern in PLACEHOLDER_PATTERNS:
        text = re.sub(pattern, '', text, flags=re.IGNORECASE | re.MULTILINE)
    return normalise_ws(text).strip('*_#- ')

def make_slug(title: str) -> str:
    return re.sub('[^a-z0-9]+', '-', strip_markdown(title).lower()).strip('-')[:80] or 'local-news-update'

def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    except ValueError:
        try:
            result = parsedate_to_datetime(str(value).strip())
        except (TypeError, ValueError, OverflowError):
            return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)

def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')

def is_fresh(value: datetime | None) -> bool:
    if value is None:
        return False
    age = utc_now() - value
    if not timedelta(minutes=-30) <= age <= timedelta(hours=MAX_NEWS_AGE_HOURS):
        return False
    if SAME_DAY_ONLY:
        return is_current_uk_day(value)
    return True

def _plain_text(value: Any) -> str:
    raw = str(value or '')
    if '<' in raw and '>' in raw:
        raw = BeautifulSoup(raw, 'lxml').get_text(' ', strip=True)
    return normalise_ws(raw)

def _term_pattern(term: str) -> str:
    return f'(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])'

def _contains_term(text: str, term: str) -> bool:
    return bool(re.search(_term_pattern(term), text, flags=re.IGNORECASE))

def _has_geographical_context(text: str, term: str) -> bool:
    term_pattern = _term_pattern(term)
    prefix_pattern = '|'.join((re.escape(prefix) for prefix in PLACE_CONTEXT_PREFIXES))
    suffix_pattern = '|'.join((re.escape(suffix) for suffix in PLACE_CONTEXT_SUFFIXES))
    before = f'\\b(?:{prefix_pattern})\\s+(?:the\\s+)?{term_pattern}'
    after = f"{term_pattern}(?:'s)?\\s+(?:{suffix_pattern})\\b"
    qualified = f'{term_pattern}\\s*,\\s*(?:Rochdale|Greater Manchester)\\b'
    postcode_context = f'{term_pattern}.{{0,80}}\\b(?:OL|M)\\d{{1,2}}\\s*\\d[A-Z]{{2}}\\b'
    return any((re.search(pattern, text, flags=re.IGNORECASE) for pattern in (before, after, qualified, postcode_context)))

def locality_evidence(text: str, source_name: str='', source_url: str='') -> dict[str, Any]:
    plain = _plain_text(text)
    evidence: list[str] = []
    score = 0
    if source_is_denied(source_name, source_url):
        return {'local': False, 'score': 0, 'evidence': ['denied-source']}
    if source_name.startswith(TRUSTED_LOCAL_SOURCE_PREFIXES):
        score += 5
        evidence.append(f'trusted-source:{source_name}')
    if _contains_term(plain, 'rochdale'):
        score += 5
        evidence.append('place:rochdale')
    for term in sorted(UNAMBIGUOUS_LOCAL_TERMS - {'rochdale'}, key=len, reverse=True):
        if _contains_term(plain, term):
            score += 2
            evidence.append(f'place:{term}')
    for term in sorted(AMBIGUOUS_LOCAL_TERMS, key=len, reverse=True):
        if _has_geographical_context(plain, term):
            score += 2
            evidence.append(f'contextual-place:{term}')
    return {'local': score >= 2, 'score': score, 'evidence': evidence}

def detect_area(text: str, fallback: str='rochdale') -> str:
    plain = _plain_text(text)
    for area, terms in AREA_KEYWORDS.items():
        if area == 'rochdale':
            continue
        for term in sorted(terms, key=len, reverse=True):
            if term in AMBIGUOUS_LOCAL_TERMS:
                if _has_geographical_context(plain, term):
                    return area
            elif _contains_term(plain, term):
                return area
    if _contains_term(plain, 'rochdale'):
        return 'rochdale'
    return fallback

def is_local(text: str, source_name: str, source_url: str='') -> bool:
    return bool(locality_evidence(text, source_name, source_url)['local'])

def article_is_local(article: dict[str, Any]) -> bool:
    combined = ' '.join([str(article.get('title') or ''), str(article.get('excerpt') or ''), str(article.get('content_html') or ''), str(article.get('event_location') or '')])
    return is_local(combined, str(article.get('source_name') or ''), str(article.get('source_url') or ''))
from rewrite_safety import excessive_source_overlap
import immediate_news
import men_newsletter
import story_checks
from selection_policy import PUBLISH_CATEGORIES, ROCHDALE_WARDS, balanced_select, is_classified_listing_post, is_job_or_career_post, ward_for_item
import same_event
from story_identity import authority_score, build_story_key, dedupe_article_records, merge_article_records, same_story, strip_publisher_suffix
from story_blocklist import is_blocked_article, is_blocked_text, load_blocklist as load_story_blocklist
from locality_rules import (
    AREA_KEYWORDS, LOCAL_TERMS, article_is_local, detect_area, has_disqualifying_evidence,
    is_local, locality_evidence, normalise_text as locality_text, overseas_namesake,
    source_is_denied as locality_source_is_denied, mask_non_place_mentions,
    headline_places_story_elsewhere, copy_has_borough_angle,
)

OWN_PUBLICATION_DOMAIN = 'rochdaledaily.co.uk'


def is_own_publication(candidate: Any) -> bool:
    """A lead that is one of Rochdale Daily's own published pages.

    Measured 30 Nov 2026: 40 of the 126 leads in the reservoir were Rochdale
    Daily articles that Google News had indexed (publisher "Rochdaledaily" /
    "rochdaledaily.co.uk"). Five were rewritten and published a second time
    under a new address -- the Awaab's Law, White Lion's Got Talent, Whitworth
    music pupils, Lower Lane roadworks and Todmorden station stories each ran
    twice. Our own story is never source material for a new one.

    Used only for incoming leads. It must not go into source_is_denied: that
    test also runs on finished articles, and the paper's own editorial
    records name "Rochdale Daily" as their source.
    """
    urls = [str(getattr(candidate, name, '') or '') for name in ('source_url', 'publisher_home_url')]
    if any(domain_of(url) == OWN_PUBLICATION_DOMAIN for url in urls if url):
        return True
    name = normalise_ws(str(getattr(candidate, 'source_name', '') or '')).lower()
    return name in {'rochdaledaily', 'rochdaledaily.co.uk', 'rochdale daily', 'www.rochdaledaily.co.uk'}


def source_is_denied(source_name: str='', source_url: str='') -> bool:
    """Keep Roch Valley Radio allowed while hard-blocking prohibited outlets.

    autouncle.co.uk (used-car classifieds) and tes.com (teaching-job listings
    and their "no results" SEO templates) both reached the live site through
    Google News RSS entries, where the entry's own <source> element exposes
    the real publisher domain, so this check fires at collection time. Names
    are matched by substring, so only 'autouncle' is safe to add as a name;
    'tes' as a bare substring would collide with ordinary source names.
    """
    name = normalise_ws(source_name).lower()
    domain = domain_of(source_url)
    # Trusted newsrooms are always eligible as sources. This is NOT permission
    # to publish unverified, stale, duplicated, or copied article content.
    if _always_discover_news_domain(domain) or (
        domain in {'news.google.com', 'google.com', ''}
        and (name.startswith('roch valley radio') or name.startswith('rochdale times')
             or name.startswith('manchester evening news'))
    ):
        return False
    if domain in {'rochdaleonline.co.uk', 'pressreader.com', 'rochdaleobserver.co.uk', 'autouncle.co.uk', 'tes.com', 'tiktok.com', 'youtube.com', 'youtu.be', 'reddit.com', 'old.reddit.com'}:
        return True
    if any((blocked in name for blocked in ('rochdale online', 'rochdale observer', 'pressreader', 'autouncle', 'tiktok', 'postcode info', 'reddit'))):
        return True
    return locality_source_is_denied(source_name, source_url)
ROCHDALE_TRAFFIC_AREA_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (('heywood', ('\\bm62\\s+(?:junction|j)\\s*19\\b', '\\bpilsworth road\\b', "\\bqueen'?s park road\\b")), ('rochdale', ('\\bm62\\s+(?:junction|j)\\s*20\\b', '\\ba627\\s*\\(m\\)\\b', '\\bedinburgh way\\b', '\\broch valley way\\b', '\\bmilnrow road\\b', '\\bsandbrook park\\b')), ('milnrow', ('\\bm62\\s+(?:junction|j)\\s*21\\b', '\\belizabethan way\\b')), ('middleton', ('\\bmanchester new road\\b', '\\ba664\\b.{0,100}\\bmiddleton\\b', '\\bmiddleton\\b.{0,100}\\ba664\\b')), ('littleborough', ('\\bhare hill road\\b', '\\ba58\\b.{0,100}\\blittleborough\\b', '\\blittleborough\\b.{0,100}\\ba58\\b')))
TRAFFIC_CONTEXT_RE = re.compile('\\b(?:traffic|collision|crash|incident|roadworks|road work|road closed|road closure|closed|closure|lane closed|lane closure|carriageway|congestion|delay|delays|diversion|temporary traffic lights|motorway)\\b', flags=re.IGNORECASE)

# A live traffic page carries standing furniture even when nothing is wrong -
# "check for updates before setting out", "speed cameras noted on the map",
# "traffic incidents have been reported". That furniture matches the generic
# words in TRAFFIC_CONTEXT_RE ("traffic", "incident") and used to be published
# as an article that announced incidents and then named none. A real incident
# instead names something concrete: a specific road, a collision, a closure, a
# queue. This pattern matches only those concrete terms, so a block with zero
# hits is boilerplate and must not become a story. Deliberately excludes the
# bare words "traffic" and "incident", which the empty page always contains.
TRAFFIC_INCIDENT_SUBSTANCE_RE = re.compile(
    '\\b(?:collision|crash|roadworks|road work|road closed|road closure|'
    'lane closed|lane closure|carriageway|congestion|queue|queueing|queuing|'
    'delay|delays|diversion|temporary traffic lights|broken[- ]down|'
    'overturned|jack[- ]?knifed|obstruction|flooding|'
    'm62|a627|a664|a58|junction\\s*\\d|j\\d{1,2})\\b',
    flags=re.IGNORECASE,
)

def rochdale_traffic_area(text: str) -> str:
    plain = normalise_ws(text)
    if not TRAFFIC_CONTEXT_RE.search(plain):
        return ''
    for area, patterns in ROCHDALE_TRAFFIC_AREA_PATTERNS:
        if any((re.search(pattern, plain, flags=re.IGNORECASE) for pattern in patterns)):
            return area
    return ''

def source_text_is_local(text: str, source_name: str='', source_url: str='', trusted_local: bool=False) -> bool:
    """Fail closed when explicit external geography contradicts a local name.

    Trusted publishers and names such as Castleton are positive evidence, not a
    licence to ignore phrases such as "Hudson, NY" or "New York". The
    disqualifying-geography veto must therefore run before every positive path.
    """
    if source_is_denied(source_name, source_url):
        return False
    if has_disqualifying_evidence(text, source_name, source_url):
        return False
    return bool(
        trusted_local
        or is_local(text, source_name, source_url)
        or rochdale_traffic_area(text)
    )

def source_text_area(text: str, fallback: str='', source_name: str='', source_url: str='', trusted_local: bool=False) -> str:
    if source_is_denied(source_name, source_url):
        return ''
    if has_disqualifying_evidence(text, source_name, source_url):
        return ''
    area = detect_area(text, fallback, source_name, source_url)
    if area:
        return area
    traffic_area = rochdale_traffic_area(text)
    if traffic_area:
        return traffic_area
    return fallback if trusted_local else ''

def location_query_result_allowed(
    text: str,
    source_name: str = '',
    source_url: str = '',
    location_slug: str = '',
) -> bool:
    """Reject a location-query result when it contains a known external match.

    The requested search location is metadata only and never proves locality. The
    normal source_text_is_local() check must still pass using the actual headline,
    summary, publisher identity, URL or article content. This guard specifically
    stops ambiguous searches such as Norden from accepting Norden in Swanage or a
    Stevenage/Hertfordshire result.
    """
    slug = normalise_ws(location_slug).lower()
    if not slug:
        return True
    profile = LOCATION_BY_SLUG.get(slug)
    if profile is None:
        log.warning('Rejected result from unknown location query: %s', slug)
        return False
    actual_result_text = normalise_ws(f'{text} {source_name} {source_url}').casefold()
    for reject_term in profile.reject_terms:
        term = normalise_ws(reject_term).casefold()
        if term and term in actual_result_text:
            log.info(
                'Rejected external match for %s query because result contained %r: %s',
                profile.name,
                reject_term,
                source_name or source_url,
            )
            return False
    return True

def live_category(text: str, fallback: str) -> str:
    detected = categorise(text)
    if detected == 'traffic':
        return 'traffic'
    if detected != 'news' and fallback == 'news':
        return detected
    return fallback or detected or 'news'

def should_drop(text: str, url: str='') -> bool:
    low = text.lower()
    return is_job_or_career_post(text, url) or is_classified_listing_post(text, url) or any((re.search(pattern, low) for pattern in DROP_PATTERNS))

def is_sensitive(text: str, category: str) -> bool:
    """Crime is never routed through the sensitive-story publication path.

    This function remains for non-crime material only. Crime candidates go
    through the standard grounded rewrite like every other category.
    """
    if category == 'crime':
        return False
    if any((re.search(pattern, text, flags=re.IGNORECASE) for pattern in SENSITIVE_PATTERNS)):
        return True
    if re.search(CHILD_MENTION_PATTERN, text, flags=re.IGNORECASE) and re.search(SAFEGUARDING_CONTEXT_PATTERN, text, flags=re.IGNORECASE):
        return True
    return False

def load_robots(base: str):
    """Fetch and parse robots.txt. Returns None when it could not be SERVED.

    RobotFileParser.read() turns a 401 or 403 on /robots.txt into
    disallow_all = True and does NOT raise, so the `except Exception` below it
    never fired and every URL on that host was refused in silence. Plenty of
    public-sector and news sites answer 403 to datacentre IPs -- GitHub Actions
    runners included -- and that answer covers robots.txt too.

    The cost, measured 30 August 2026: 19 hosts recorded as "robots denied",
    among them gmp.police.uk, news.tfgm.com, northernrailway.co.uk,
    unitedutilities.com, nationalhighways.co.uk and aboutmanchester.co.uk.
    None of them disallow news crawling -- GMP's real robots.txt was fetched by
    hand and permits every URL this pipeline asks for. Whole beats were
    disappearing because a CDN would not serve a text file.

    Going through SESSION makes the status code visible, so a refusal can be
    told apart from a failure. Rules apply only on a 200.
    """
    try:
        response = SESSION.get(urljoin(base, '/robots.txt'), timeout=REQUEST_TIMEOUT)
    except Exception as error:
        log.warning('robots.txt unreachable for %s (%s); allowing a standard public-page request.', base, error)
        return None
    status = int(getattr(response, 'status_code', 0) or 0)
    if status != 200:
        log.warning('robots.txt for %s returned %s, so it states no policy; allowing a standard public-page request.', base, status)
        return None
    try:
        # Wildcard-aware (robots_rules.py): Python 3.11's parser ignores
        # Disallow rules that use * or $.
        import robots_rules
        robot = robots_rules.parse(response.text or '')
    except Exception as error:
        log.warning('robots.txt for %s could not be parsed (%s); allowing a standard public-page request.', base, error)
        return None
    return robot

def robots_allows(url: str) -> bool:
    if not RESPECT_ROBOTS:
        return True
    parsed = urlparse(url)
    base = f'{parsed.scheme}://{parsed.netloc}'
    if base not in ROBOTS_CACHE:
        ROBOTS_CACHE[base] = load_robots(base)
    robot = ROBOTS_CACHE[base]
    if robot is None:
        return True
    try:
        import robots_rules
        return robots_rules.can_fetch(robot, SESSION.headers['User-Agent'], url)
    except Exception:
        return True

def fetch_html(url: str) -> tuple[str, str]:
    if not robots_allows(url):
        canonical = canonicalise_url(url)
        if canonical not in ROBOTS_DENIED_SEEN:
            ROBOTS_DENIED_SEEN.add(canonical)
            ROBOTS_DENIED_URLS.append(canonical)
            log.info('robots.txt declined direct fetch; relying on RSS, indexed search results or authorised APIs instead: %s', canonical)
        raise PermissionError(f'robots.txt does not permit fetching {url}')
    domain = domain_of(url)
    if domain in BENCHED_DOMAINS:
        if domain not in SLOW_DOMAIN_SKIPPED_LOGGED:
            SLOW_DOMAIN_SKIPPED_LOGGED.add(domain)
            log.info('Skipping %s: benched by an earlier run after repeated timeouts.', domain)
        raise TimeoutError(f'{domain} is benched after failing in an earlier run')
    if SLOW_DOMAIN_FAILURES.get(domain, 0) >= _domain_failure_threshold(domain):
        if domain not in SLOW_DOMAIN_SKIPPED_LOGGED:
            SLOW_DOMAIN_SKIPPED_LOGGED.add(domain)
            log.warning('Skipping further requests to %s for the rest of this run: %d consecutive timeouts/connection failures.', domain, SLOW_DOMAIN_FAILURES[domain])
        raise TimeoutError(f'{domain} exceeded the timeout failure threshold this run; skipping without retry')
    try:
        response = SESSION.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
        SLOW_DOMAIN_FAILURES[domain] = SLOW_DOMAIN_FAILURES.get(domain, 0) + 1
        raise
    response.raise_for_status()
    content_type = response.headers.get('content-type', '')
    if 'html' not in content_type and '<html' not in response.text[:500].lower():
        raise ValueError(f'Not an HTML page: {content_type}')
    return (response.url, response.text)

def first_meta(soup: BeautifulSoup, selectors: Iterable[tuple[str, dict[str, str]]]) -> str:
    for tag, attrs in selectors:
        node = soup.find(tag, attrs=attrs)
        if node and node.get('content'):
            return normalise_ws(node.get('content'))
    return ''

def extract_jsonld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for node in soup.find_all('script', attrs={'type': 'application/ld+json'}):
        raw = node.string or node.get_text()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        queue = payload if isinstance(payload, list) else [payload]
        for item in queue:
            if isinstance(item, dict) and isinstance(item.get('@graph'), list):
                queue.extend(item['@graph'])
            elif isinstance(item, dict):
                objects.append(item)
    return objects

def image_from_jsonld(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return image_from_jsonld(value[0])
    if isinstance(value, dict):
        return str(value.get('url') or value.get('contentUrl') or '')
    return ''

def render_html(url: str) -> tuple[str, str]:
    """Fetch a page through headless Chromium and return (final_url, html).

    robots.txt is honoured exactly as in fetch_html: a browser render is a
    convenience for pages whose markup is assembled client-side, not a way
    round a publisher's stated wishes. No cookies are injected, no login
    wall is crossed and no anti-bot control is defeated.
    """
    if not robots_allows(url):
        canonical = canonicalise_url(url)
        if canonical not in ROBOTS_DENIED_SEEN:
            ROBOTS_DENIED_SEEN.add(canonical)
            ROBOTS_DENIED_URLS.append(canonical)
            log.info('robots.txt declined browser render: %s', canonical)
        raise PermissionError(f'robots.txt does not permit fetching {url}')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--disable-dev-shm-usage', '--no-sandbox', '--disable-blink-features=AutomationControlled'])
        try:
            context = browser.new_context(locale='en-GB', timezone_id='Europe/London', viewport={'width': 1440, 'height': 1100}, user_agent=SESSION.headers['User-Agent'])
            page = context.new_page()
            page.set_default_timeout(BROWSER_RENDER_TIMEOUT_MS)
            page.goto(url, wait_until='domcontentloaded')
            try:
                # The listing arrives after hydration, so wait for the network
                # to settle rather than for any one selector, which would tie
                # this to a single site's markup.
                page.wait_for_load_state('networkidle')
            except PlaywrightTimeoutError:
                log.debug('networkidle not reached for %s; using the markup present at timeout', url)
            final_url = page.url or url
            html = page.content()
            return final_url, html
        finally:
            browser.close()

def fetch_markup(url: str, render: bool = False) -> tuple[str, str]:
    """Plain fetch, or a browser render when the source asks for one."""
    if not render:
        return fetch_html(url)
    if not BROWSER_RENDER_ENABLED:
        log.info('Browser render skipped on this frequent run; the browser-enabled run will collect %s', url)
        raise TimeoutError('browser rendering disabled for this run')
    try:
        return render_html(url)
    except PermissionError:
        raise
    except Exception as exc:
        # A browser failure must not be silent: an unrendered page looks
        # like a source with no content, which is indistinguishable from a
        # wrong link_pattern.
        log.warning('Browser render failed for %s: %s', url, exc)
        raise

_VISIBLE_MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'aug': 8,
    'sep': 9, 'sept': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}
_VISIBLE_DATE_RE = re.compile(
    r'\b(?:(?P<d1>\d{1,2})(?:st|nd|rd|th)?\s+(?P<m1>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?,?\s+(?P<y1>20\d{2})'
    r'|(?P<m2>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?\s+(?P<d2>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y2>20\d{2})'
    r'|(?P<d3>\d{1,2})/(?P<m3>\d{1,2})/(?P<y3>20\d{2}))\b',
    re.IGNORECASE,
)
# Element classes that mark a publication date, and the ones that do not.
_PUBLISH_CLASS_RE = re.compile(r'date|publish|posted', re.IGNORECASE)
_NOT_PUBLISH_CLASS_RE = re.compile(r'updat|modif|event|expir|deadline|clos|start|end|print', re.IGNORECASE)
_PUBLISH_LABEL_RE = re.compile(r'\b(?:posted|published|publication date|date published|news date)\b', re.IGNORECASE)


def _visible_date_value(text: str) -> datetime | None:
    match = _VISIBLE_DATE_RE.search(text or '')
    if not match:
        return None
    try:
        if match.group('y1'):
            day, month, year = int(match.group('d1')), _VISIBLE_MONTHS[match.group('m1')[:3].lower()], int(match.group('y1'))
        elif match.group('y2'):
            day, month, year = int(match.group('d2')), _VISIBLE_MONTHS[match.group('m2')[:3].lower()], int(match.group('y2'))
        else:
            day, month, year = int(match.group('d3')), int(match.group('m3')), int(match.group('y3'))  # UK order
        value = datetime(year, month, day, tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return None
    if value > utc_now() + timedelta(days=1):
        return None  # a date in the future is an event or deadline, never publication
    return value


def visible_publication_date(soup: BeautifulSoup) -> str:
    """A publication date the publisher PRINTS on the page, when it is labelled as one.

    Many public-sector sites carry no metadata date at all and print it as text:
    Northern Care Alliance in <p class="main__date">14 October 2026</p>, Pennine
    Care "Published on: 13th October 2026" in .publish-date, RBH in
    .m-news__published, Rochdale Development Agency "Posted by on 14 Oct 2026"
    under the headline. Measured 19 Oct 2026, every sampled article from those
    sites was discarded as undated. Only dates that the page itself marks as the
    publication date are accepted - never "last updated", event or closing dates,
    and never a bare date found somewhere in the body.
    """
    found: list[datetime] = []
    for node in soup.find_all(True, attrs={'class': True}):
        classes = ' '.join(node.get('class') or [])
        if not _PUBLISH_CLASS_RE.search(classes) or _NOT_PUBLISH_CLASS_RE.search(classes):
            continue
        text = normalise_ws(node.get_text(' ', strip=True))
        if 0 < len(text) <= 120:
            value = _visible_date_value(text)
            if value and value not in found:
                found.append(value)
    if not found:
        scope = soup.select_one('article') or soup.select_one('main') or soup
        for node in scope.find_all(['p', 'span', 'small', 'li']):
            if _NOT_PUBLISH_CLASS_RE.search(' '.join(node.get('class') or [])):
                continue
            text = normalise_ws(node.get_text(' ', strip=True))
            label = _PUBLISH_LABEL_RE.search(text) if 0 < len(text) <= 120 else None
            if not label:
                continue
            value = _visible_date_value(text[label.start():])
            if value and value not in found:
                found.append(value)
    # Three or more different publication dates is a LIST of articles (a
    # listing, archive or "latest news" page), not one story. Never date it,
    # or a listing page could pass as a fresh article.
    if len(found) >= 3:
        return ''
    return found[0].isoformat() if found else ''


def page_metadata(url: str, render: bool = False) -> dict[str, str]:
    final_url, raw_html = fetch_markup(url, render=render)
    soup = BeautifulSoup(raw_html, 'lxml')
    jsonld = extract_jsonld(soup)
    title = first_meta(soup, [('meta', {'property': 'og:title'}), ('meta', {'name': 'twitter:title'})])
    site_name = first_meta(soup, [('meta', {'property': 'og:site_name'}), ('meta', {'name': 'application-name'})])
    if title and site_name and title.casefold() == site_name.casefold():
        # Some sites put their own name in og:title on every page (Rochdale
        # Development Agency did, 19 Oct 2026), so every story was headlined
        # "Rochdale Development Agency". The page's own headline wins then.
        h1 = soup.find('h1')
        headline = normalise_ws(h1.get_text(' ', strip=True) if h1 else '')
        if headline and headline.casefold() != site_name.casefold():
            title = headline
    if not title:
        h1 = soup.find('h1')
        title = normalise_ws(h1.get_text(' ', strip=True) if h1 else '')
    if not title and soup.title:
        title = normalise_ws(soup.title.get_text(' ', strip=True))
    description = first_meta(soup, [('meta', {'property': 'og:description'}), ('meta', {'name': 'description'}), ('meta', {'name': 'twitter:description'})])
    image_url = first_meta(soup, [('meta', {'property': 'og:image:secure_url'}), ('meta', {'property': 'og:image'}), ('meta', {'name': 'twitter:image'})])
    published = first_meta(soup, [('meta', {'property': 'article:published_time'}), ('meta', {'name': 'article:published_time'}), ('meta', {'name': 'date'}), ('meta', {'name': 'pubdate'}), ('meta', {'itemprop': 'datePublished'})])
    modified = first_meta(soup, [('meta', {'property': 'article:modified_time'}), ('meta', {'itemprop': 'dateModified'})])
    event_start = ''
    event_end = ''
    event_location = ''
    content_type = 'article'
    body_parts: list[str] = []
    for item in jsonld:
        kind = item.get('@type')
        kinds = set(kind if isinstance(kind, list) else [kind])
        if 'Event' in kinds:
            content_type = 'event'
            title = title or normalise_ws(item.get('name'))
            description = description or normalise_ws(item.get('description'))
            event_start = event_start or normalise_ws(item.get('startDate'))
            event_end = event_end or normalise_ws(item.get('endDate'))
            location = item.get('location')
            if isinstance(location, dict):
                address = location.get('address')
                if isinstance(address, dict):
                    event_location = normalise_ws(' '.join((str(address.get(key) or '') for key in ('streetAddress', 'addressLocality', 'postalCode'))))
                event_location = event_location or normalise_ws(location.get('name'))
            image_url = image_url or image_from_jsonld(item.get('image'))
        if kinds.intersection({'NewsArticle', 'Article', 'ReportageNewsArticle'}):
            title = title or normalise_ws(item.get('headline') or item.get('name'))
            description = description or normalise_ws(item.get('description'))
            published = published or normalise_ws(item.get('datePublished'))
            modified = modified or normalise_ws(item.get('dateModified'))
            image_url = image_url or image_from_jsonld(item.get('image'))
            article_body = normalise_ws(item.get('articleBody'))
            if article_body:
                body_parts.append(article_body[:3500])
    if not published and content_type != 'event':
        # Only trust <time> elements inside the story itself. The first
        # <time> on the PAGE is frequently a current-date widget or a
        # related-articles sidebar, which resurrected a years-old Rochdale
        # Riverside opening story as current news.
        date_scope = soup.select_one('article') or soup.select_one('main')
        for time_node in (date_scope.find_all('time') if date_scope else []):
            candidate_date = time_node.get('datetime') or time_node.get('content')
            if parse_datetime(candidate_date):
                published = str(candidate_date)
                break
    if not published and content_type != 'event':
        published = visible_publication_date(soup)
    if not event_start and content_type == 'event':
        visible = normalise_ws(soup.get_text(' ', strip=True))
        event_start = extract_future_event_date(visible)
    if not body_parts:
        paragraphs = [normalise_ws(p.get_text(' ', strip=True)) for p in soup.select('article p, main p')]
        body_parts.extend([p for p in paragraphs if len(p) >= 40][:8])
    # 'published' is a real publication date or empty — never dateModified.
    # A site-wide template change touches dateModified on every page at
    # once, which made archive pages look freshly published. Pages exposing
    # no genuine publication date are treated as undated and rejected by
    # the is_fresh() gates: an unverifiable date is a reason not to
    # publish, not a gap to paper over.
    return {'url': canonicalise_url(final_url), 'title': strip_markdown(title), 'description': strip_markdown(description), 'published': published, 'modified': modified, 'image': urljoin(final_url, image_url) if image_url else '', 'body_excerpt': normalise_ws(' '.join(body_parts))[:5000], 'content_type': content_type, 'event_start': event_start, 'event_end': event_end, 'event_location': event_location}

def entry_datetime(entry: Any) -> datetime | None:
    for key in ('published', 'updated', 'created'):
        parsed = parse_datetime(getattr(entry, key, None))
        if parsed:
            return parsed
    for key in ('published_parsed', 'updated_parsed', 'created_parsed'):
        value = getattr(entry, key, None)
        if value:
            try:
                return datetime(*value[:6], tzinfo=timezone.utc)
            except Exception:
                pass
    return None

def rss_image(entry: Any) -> str:
    for attr in ('media_content', 'media_thumbnail'):
        for item in getattr(entry, attr, None) or []:
            if isinstance(item, dict) and item.get('url'):
                return str(item['url'])
    for item in getattr(entry, 'enclosures', None) or []:
        if isinstance(item, dict) and str(item.get('type') or '').startswith('image/') and item.get('href'):
            return str(item['href'])
    return ''

def google_news_sources() -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    exclusions = ' when:1d -site:rochdaleonline.co.uk -vacancy -vacancies -careers -recruitment -hiring -apprenticeship -internship'
    for index, spec in enumerate(SEARCH_QUERY_SPECS, start=1):
        sources.append({
            'name': f'Google News — {spec.label}',
            'url': f'https://news.google.com/rss/search?q={quote_plus(spec.query + exclusions)}&hl=en-GB&gl=GB&ceid=GB:en',
            'default_area': 'rochdale',
            'aggregator': 'google',
            'query_label': spec.label,
            'query_category': spec.category,
            'query_ward': spec.ward,
            'query_person': spec.person,
            'query_location_slug': spec.location_slug,
            'query_location_name': spec.location_name,
        })
    # TfGM's newsroom listing is populated by JavaScript. Keep an indexed
    # discovery route in the fast lane, where browser rendering is disabled.
    query = 'site:news.tfgm.com (Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow) when:2d'
    sources.append({
        'name': 'Google News — TfGM borough updates',
        'url': f'https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-GB&gl=GB&ceid=GB:en',
        'default_area': 'rochdale', 'aggregator': 'google',
        'query_label': 'TfGM borough updates', 'query_category': 'transport',
    })
    # The MEN's own feed refuses GitHub Actions (HTTP 403, every run). The
    # immediate-news monitor reads the MEN through this query; reading it in
    # every lane too means the story the monitor flags is in the run it starts
    # (immediate_news.py, editor 17 Nov 2026).
    sources.append({
        'name': 'Google News — MEN borough updates',
        'url': immediate_news.MEN_BOROUGH_FEED,
        'default_area': 'rochdale', 'aggregator': 'google',
        'query_label': 'MEN borough updates', 'query_category': '',
    })
    return sources


# --- Google News as discovery-only: resolve to the publisher via <source> -----
# Google News RSS never gives a usable article image and its wrapper link can't
# be decoded to the publisher without Google's fragile endpoint. But each RSS
# item DOES name its publisher (<source> title + homepage href). We use that
# identity to consult the publisher's OWN feed, match the headline, and take the
# real article URL and image from there. Nothing here touches the wrapper, so
# Google cannot break it; the cost is bounded because feeds are fetched once per
# publisher per run and cached.
GOOGLE_NEWS_PUBLISHER_RESOLUTION = os.getenv(
    'GOOGLE_NEWS_PUBLISHER_RESOLUTION', 'true'
).lower() not in {'0', 'false', 'no', 'off'}
PUBLISHER_FEED_DISCOVERY = os.getenv(
    'PUBLISHER_FEED_DISCOVERY', 'true'
).lower() not in {'0', 'false', 'no', 'off'}
PUBLISHER_FEED_MATCH_THRESHOLD = float(
    os.getenv('PUBLISHER_FEED_MATCH_THRESHOLD', '0.6')
)
# Fast path: publisher domain -> a feed known to carry their local stories.
PUBLISHER_FEED_HINTS: dict[str, str] = {
    'bbc.co.uk': 'https://feeds.bbci.co.uk/news/england/manchester/rss.xml',
    'bbc.com': 'https://feeds.bbci.co.uk/news/england/manchester/rss.xml',
}
for _rss_source in RSS_SOURCES:
    _pub_domain = str(_rss_source.get('publisher_domain') or '').lower()
    if _pub_domain:
        PUBLISHER_FEED_HINTS.setdefault(_pub_domain, _rss_source['url'])
_TITLE_MATCH_STOPWORDS = {
    'after', 'again', 'against', 'amid', 'over', 'with', 'from', 'into', 'that',
    'this', 'their', 'there', 'about', 'could', 'would', 'have', 'been', 'says',
    'said', 'more', 'news', 'update', 'updates', 'rochdale', 'greater',
    'manchester', 'live', 'latest',
}
_PUBLISHER_FEED_URL_CACHE: dict[str, str] = {}
_PUBLISHER_FEED_ENTRIES_CACHE: dict[str, list[Any]] = {}


def _title_match_tokens(text: str) -> set[str]:
    cleaned = strip_publisher_suffix(strip_markdown(text))
    return {
        token for token in re.findall(r'[a-z0-9]+', cleaned.lower())
        if len(token) >= 4 and token not in _TITLE_MATCH_STOPWORDS
    }


def _publisher_feed_url(home_url: str) -> str:
    """Return a feed URL for the publisher, discovering it once per host."""
    host = domain_of(home_url)
    if not host:
        return ''
    if host in _PUBLISHER_FEED_URL_CACHE:
        return _PUBLISHER_FEED_URL_CACHE[host]
    feed = PUBLISHER_FEED_HINTS.get(host, '')
    if not feed and PUBLISHER_FEED_DISCOVERY:
        base = home_url if home_url.startswith(('http://', 'https://')) else f'https://{host}'
        try:
            final_url, raw_html = fetch_html(base)
            soup = BeautifulSoup(raw_html, 'lxml')
            for link in soup.find_all('link', href=True):
                rels = link.get('rel') or []
                rels = rels if isinstance(rels, list) else [rels]
                if 'alternate' not in {str(r).lower() for r in rels}:
                    continue
                link_type = str(link.get('type') or '').lower()
                if 'rss' in link_type or 'atom' in link_type or 'xml' in link_type:
                    feed = urljoin(final_url, str(link.get('href')))
                    break
        except Exception as exc:
            log.debug('Publisher feed discovery failed for %s: %s', host, exc)
            feed = ''
    _PUBLISHER_FEED_URL_CACHE[host] = feed
    return feed


def _publisher_feed_entries(feed_url: str) -> list[Any]:
    if not feed_url:
        return []
    if feed_url in _PUBLISHER_FEED_ENTRIES_CACHE:
        return _PUBLISHER_FEED_ENTRIES_CACHE[feed_url]
    try:
        parsed = feedparser.parse(feed_url, agent=SESSION.headers['User-Agent'])
        entries = list(parsed.entries)
    except Exception as exc:
        log.debug('Publisher feed fetch failed for %s: %s', feed_url, exc)
        entries = []
    _PUBLISHER_FEED_ENTRIES_CACHE[feed_url] = entries
    return entries


def _match_publisher_entry(headline: str, entries: list[Any]) -> Any | None:
    """Best headline match in a publisher feed, or None if nothing is confident.

    A wrong image is worse than a placeholder, so the threshold is deliberately
    strict: strong proportional overlap AND at least three shared content words.
    """
    target = _title_match_tokens(headline)
    if len(target) < 3:
        return None
    best_entry = None
    best_score = 0.0
    for entry in entries:
        entry_tokens = _title_match_tokens(getattr(entry, 'title', ''))
        if not entry_tokens:
            continue
        union = target | entry_tokens
        score = len(target & entry_tokens) / len(union) if union else 0.0
        if score > best_score:
            best_score = score
            best_entry = entry
    if best_entry is None or best_score < PUBLISHER_FEED_MATCH_THRESHOLD:
        return None
    if len(target & _title_match_tokens(getattr(best_entry, 'title', ''))) < 3:
        return None
    return best_entry


def resolve_google_candidate_to_publisher(candidate: Candidate) -> bool:
    """Rewrite a Google News wrapper candidate into a real publisher record.

    Uses only the publisher identity from the RSS <source> element. On success
    the candidate's source_url becomes the publisher's own article URL and its
    image comes from that article; the wrapper is retained as google_news_url.
    Returns False (leaving the candidate untouched) when no confident publisher
    article can be found, so the story later falls back to a branded placeholder
    rather than to Google's logo.
    """
    if not GOOGLE_NEWS_PUBLISHER_RESOLUTION:
        return False
    if not is_disallowed_image_source(candidate.source_url):
        return False
    home = candidate.publisher_home_url
    if not home or is_disallowed_image_source(home):
        return False
    entries = _publisher_feed_entries(_publisher_feed_url(home))
    match = _match_publisher_entry(candidate.source_title, entries)
    if match is None:
        return False
    real_url = canonicalise_url(str(getattr(match, 'link', '') or ''))
    if not real_url or is_disallowed_image_source(real_url):
        return False
    image = rss_image(match)
    meta: dict[str, str] = {}
    try:
        meta = page_metadata(real_url)
    except Exception as exc:
        log.debug('Publisher metadata lookup failed for %s: %s', real_url, exc)

    # A Google News RSS timestamp is a discovery/index signal, not proof that
    # the publisher article itself is new. Resurfaced archive/history pages can
    # receive a fresh Google timestamp years after the event. Once we resolve a
    # wrapper to the publisher, replace Google's timestamp with the publisher's
    # own publication date (page metadata first, publisher feed second). If the
    # publisher supplies no verifiable date, fail closed rather than presenting
    # an old page as fresh news.
    publisher_published = parse_datetime(meta.get('published')) or entry_datetime(match)

    candidate.google_news_url = candidate.source_url
    candidate.source_url = real_url
    candidate.source_published_at = iso_utc(publisher_published) if publisher_published else ''
    if meta.get('title'):
        candidate.source_title = strip_markdown(meta['title'])
    if meta.get('description'):
        candidate.source_summary = strip_markdown(meta['description'])
    if meta.get('body_excerpt'):
        candidate.source_body_excerpt = normalise_ws(meta['body_excerpt'])[:5000]
    image = image or meta.get('image', '')
    if image:
        candidate.image_candidate_url = image
    log.info(
        'Resolved Google News item to publisher via <source>: %s -> %s',
        candidate.source_name or domain_of(home),
        real_url,
    )
    return True


# Feeds that failed outright this run, by name, for scraper_status.json.
RSS_FEED_FAILURES: dict[str, str] = {}



# Per-run state for the MEN MyRochdale newsletter lane (see men_newsletter.py).
MEN_NEWSLETTER_LEDGER: Any = None
MEN_NEWSLETTER_ACTIVE_KEYS: set[str] = set()
# Feeds that answered but carried no items: status/type tell a block page or a
# moved feed from a quiet one. Measured 3 Nov 2026: all four MEN section feeds
# had returned 0 items on every run since at least 20 Oct, with no warning.
RSS_FEED_EMPTY: dict[str, dict[str, Any]] = {}


def _men_entry_is_men(entry: Any) -> bool:
    source = getattr(entry, 'source', None)
    href = str(source.get('href') or '') if isinstance(source, dict) else ''
    link = str(getattr(entry, 'link', '') or '')
    return men_newsletter.PUBLISHER_DOMAIN in href or men_newsletter.PUBLISHER_DOMAIN in domain_of(link)


def collect_men_newsletter_candidates(now: datetime | None = None, parse: Any = None, sleep: Any = None) -> list[Candidate]:
    """One must-cover candidate per newsletter story that resolves to a MEN article.

    The newsletter is a list of stories to run, not leads to weigh, so a match
    is NOT put through the RSS age/locality filters. A headline with no match
    stays not_found in reports/men_newsletter_coverage.json and is searched
    again later; no other source stands in for it.
    """
    global MEN_NEWSLETTER_LEDGER, MEN_NEWSLETTER_ACTIVE_KEYS
    now = now or utc_now()
    parse = parse or (lambda url: feedparser.parse(url, agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'))
    sleep = sleep or time.sleep
    ledger = men_newsletter.CoverageLedger()
    MEN_NEWSLETTER_LEDGER = ledger
    stories = men_newsletter.load_stories(now)
    MEN_NEWSLETTER_ACTIVE_KEYS = {men_newsletter.story_key(story['headline']) for story in stories}
    window_start = now - timedelta(days=men_newsletter.WINDOW_DAYS + 1)
    queries = 0
    candidates: list[Candidate] = []
    for story in stories:
        row = ledger.record(story)
        if row.get('status') in men_newsletter.TERMINAL_STATUSES:
            continue
        best: tuple[float, datetime, Any] | None = None
        if row.get('resolved_url'):
            best_entry = {'link': row['resolved_url'], 'title': row.get('resolved_title') or story['headline'],
                          'published': row.get('resolved_published_at') or story['received_at']}
        else:
            best_entry = None
            if not ledger.needs_search(row, now):
                continue
            for kind, url in men_newsletter.search_urls(story['headline']):
                if queries >= men_newsletter.MAX_QUERIES_PER_RUN:
                    break
                queries += 1
                if queries > 1:
                    sleep(GOOGLE_NEWS_REQUEST_DELAY_SECONDS)
                try:
                    feed = parse(url)
                except Exception as exc:
                    row['reason'] = f'search failed: {type(exc).__name__}'[:160]
                    continue
                for entry in list(getattr(feed, 'entries', []) or [])[:40]:
                    title = strip_markdown(getattr(entry, 'title', ''))
                    published = entry_datetime(entry)
                    if not title or not _men_entry_is_men(entry):
                        continue
                    if published is None or published < window_start or published > now + timedelta(minutes=30):
                        continue
                    if not men_newsletter.is_match(story['headline'], title):
                        continue
                    score, _shared = men_newsletter.title_match(story['headline'], title)
                    if best is None or (score, published) > (best[0], best[1]):
                        best = (score, published, entry)
                if best is not None:
                    break
            row['searches'] = int(row.get('searches') or 0) + 1
            row['last_searched_at'] = iso_utc(now)
            if best is None:
                ledger.set(row, 'not_found', now, reason=row.get('reason') or 'no MEN article matched the exact or keyword search')
                continue
            entry = best[2]
            best_entry = {'link': str(getattr(entry, 'link', '') or ''), 'title': strip_markdown(getattr(entry, 'title', '')),
                          'published': iso_utc(best[1]), 'summary': str(getattr(entry, 'summary', '') or ''),
                          'source': getattr(entry, 'source', None), 'image': rss_image(entry)}
        summary_html = str(best_entry.get('summary') or '')
        summary = strip_markdown(BeautifulSoup(summary_html, 'lxml').get_text(' ', strip=True)) if summary_html else ''
        title = men_newsletter.clean_title(best_entry['title'])
        source_meta = best_entry.get('source')
        home_url = str(source_meta.get('href') or '') if isinstance(source_meta, dict) else ''
        combined = f"{title} {summary} {story['headline']}"
        category = categorise(combined)
        candidate = Candidate(
            source_name='Manchester Evening News',
            source_url=canonicalise_url(best_entry['link']),
            source_title=title,
            source_summary=summary,
            source_published_at=str(best_entry.get('published') or story['received_at']),
            area=source_text_area(combined, 'rochdale', 'Manchester Evening News', best_entry['link'], True),
            category=category if category != 'news' else 'news',
            image_candidate_url=str(best_entry.get('image') or ''),
            source_body_excerpt=summary,
            discovery_query_label=men_newsletter.QUERY_LABEL,
            publisher_home_url=home_url,
            must_cover_source=men_newsletter.SOURCE_LABEL,
            newsletter_headline=story['headline'],
        )
        if source_is_denied(candidate.source_name, candidate.source_url):
            ledger.set(row, 'rejected', now, reason='matched page is on a denied source')
            continue
        ledger.set(row, 'found', now, resolved_url=candidate.source_url, resolved_title=candidate.source_title,
                   resolved_published_at=candidate.source_published_at)
        candidates.append(candidate)
    log.info('MEN MyRochdale newsletter: %d stories in window, %d matched to MEN articles this run (%d searches)',
             len(stories), len(candidates), queries)
    return candidates


def reconcile_men_newsletter_ledger(existing: list[dict[str, Any]]) -> int:
    """The ledger never says a story is covered by an article that is not live.

    A covering article can be removed afterwards (a duplicate taken down, a
    legal removal). Re-point the story at a live article on the same story,
    or reopen it. Returns the number of rows changed.
    """
    ledger = MEN_NEWSLETTER_LEDGER
    if ledger is None:
        return 0
    live = {str(item.get('slug') or '') for item in existing if item.get('slug')}
    removed_by_editor = {str(slug).lower() for slug in load_story_blocklist().get('slugs', [])}
    changed = 0
    for row in ledger.records.values():
        status = row.get('status')
        slug = str(row.get('article_slug') or row.get('removed_slug') or '')
        if not slug and status == 'not_found':
            # Rows reopened before removed_slug existed carry the slug only in
            # their reason ("its article <slug> is no longer live").
            found = re.search(r'its article ([a-z0-9-]+) (?:is no longer live|was removed)', str(row.get('reason') or ''))
            slug = found.group(1) if found else ''
        if not slug or slug in live or status in ('removed_by_editor',):
            continue
        if status not in men_newsletter.DONE_STATUSES and not (status == 'not_found' and slug):
            continue
        probe = Candidate('Manchester Evening News', row.get('resolved_url') or '', row.get('resolved_title') or row['headline'], '',
                          row.get('resolved_published_at') or row.get('received_at') or '', 'rochdale', 'news',
                          newsletter_headline=row['headline'])
        covering = find_covering_article(probe, existing)
        if covering is not None and covering.get('slug') in live:
            ledger.set(row, 'already_covered', utc_now(), article_slug=str(covering['slug']), removed_slug=slug,
                       reason=f'its article {slug} was removed; covered by {covering["slug"]}'[:240])
        elif slug.lower() in removed_by_editor:
            ledger.set(row, 'removed_by_editor', utc_now(), article_slug='', removed_slug=slug, resolved_url='',
                       reason=f'its article {slug} was taken down with Remove story; the lane will not re-create it')
        elif status in men_newsletter.DONE_STATUSES:
            ledger.set(row, 'not_found', utc_now(), article_slug='', removed_slug=slug, resolved_url='',
                       reason=f'its article {slug} is no longer live; searching again')
        else:
            continue
        changed += 1
    return changed


def record_men_newsletter_outcome(candidate: Candidate, status: str, reason: str = '', article_slug: str = '') -> None:
    ledger = MEN_NEWSLETTER_LEDGER
    if ledger is None or not candidate.newsletter_headline:
        return
    row = ledger.record({'headline': candidate.newsletter_headline, 'received_at': iso_utc(utc_now())})
    fields: dict[str, Any] = {'reason': reason[:240]}
    if article_slug:
        fields['article_slug'] = article_slug
    if status == 'rejected':
        # A page that is not an article must not be offered again.
        fields['resolved_url'] = ''
    ledger.set(row, status, utc_now(), **fields)


IMMEDIATE_MAX_PER_RUN = int(os.getenv('IMMEDIATE_MAX_PER_RUN', '4'))
IMMEDIATE_FRESH_HOURS = 6
IMMEDIATE_LAST_RUN: list[dict[str, str]] = []


def immediate_first(eligible: list[Candidate], already: list[Candidate], now: datetime | None = None) -> list[Candidate]:
    """Immediate news is written first, outside the run's cap (editor, 17 Nov 2026).

    Missing people, power and water cuts, school closures, traffic incidents,
    public warnings and live incidents (immediate_news.immediate_kind) from the
    last six hours. Measured 17 Nov 2026: the Heywood power cut took 2 h 17 min
    from the Rochdale Times to the site, partly because nothing put it ahead
    of ordinary stories. Capped so a busy hour cannot stall the run.
    """
    now = now or utc_now()
    taken = {canonicalise_url(item.source_url) for item in already}
    picks: list[tuple[datetime, Candidate]] = []
    for candidate in eligible:
        kind = immediate_news.immediate_kind(candidate.source_title)
        if not kind or canonicalise_url(candidate.source_url) in taken:
            continue
        published = parse_datetime(candidate.source_published_at)
        if published is None or now - published > timedelta(hours=IMMEDIATE_FRESH_HOURS) or published > now + timedelta(minutes=10):
            continue
        picks.append((published, candidate))
    picks.sort(key=lambda pair: pair[0], reverse=True)
    chosen = [candidate for _, candidate in picks[:IMMEDIATE_MAX_PER_RUN]]
    IMMEDIATE_LAST_RUN[:] = [{'title': c.source_title, 'source': c.source_name, 'url': c.source_url,
                              'kind': immediate_news.immediate_kind(c.source_title)} for c in chosen]
    return chosen


def select_with_must_cover(eligible: list[Candidate], must_cover: list[Candidate], select: Any, **select_kwargs: Any) -> tuple[list[Candidate], dict[str, Any]]:
    """Must-cover stories are always selected, outside the run's cap; the cap
    and balancing still apply to everything else."""
    must_urls = {canonicalise_url(item.source_url) for item in must_cover}
    must_titles = [text for item in must_cover for text in (item.newsletter_headline, item.source_title) if text]
    rest = [
        item for item in eligible
        if canonicalise_url(item.source_url) not in must_urls
        and not ({canonicalise_url(src.get('url', '')) for src in item.related_sources if src.get('url')} & must_urls)
        # Another outlet's report of the same incident must not be written
        # alongside the must-cover story in the same run.
        and not any(men_newsletter.is_match(title, item.source_title) for title in must_titles)
    ]
    limit = select_kwargs.pop('limit', len(rest))
    selected, diagnostics = select(rest, limit=min(limit, len(rest)), **select_kwargs) if rest else ([], {})
    diagnostics = dict(diagnostics or {})
    diagnostics['must_cover_selected'] = len(must_cover)
    return list(must_cover) + list(selected), diagnostics


# A newsletter story is only written from real source text. Measured 3 Nov
# 2026: a story whose Google News link never resolved was written from little
# more than its headline and gained a claim no source supports. The fast lane
# applies the same 500-character floor to unresolved Google links.
MUST_COVER_MIN_SOURCE_CHARS = 500
# How far either side of the source's date an existing article can cover it.
MUST_COVER_ARCHIVE_WINDOW = timedelta(days=14)


def find_covering_article(candidate: Candidate, existing: list[dict[str, Any]]) -> dict[str, Any] | None:
    """An existing Rochdale Daily article on the same story, matched on headline.

    Source-URL matching alone missed articles written from another outlet's
    report of the same incident: on 3 Nov 2026 the newsletter lane republished
    the gas-leak crash, the Kibriya Ahmed appeal, the deputy leader in Pakistan
    and the Ignite fire festival, all already on the site.
    """
    reference = parse_datetime(candidate.source_published_at) or utc_now()
    probes = [text for text in (candidate.newsletter_headline, candidate.source_title) if text]
    for article in existing:
        published = parse_datetime(article.get('first_published_at') or article.get('published_at'))
        if published is not None and abs(published - reference) > MUST_COVER_ARCHIVE_WINDOW:
            continue
        titles = [str(article.get(field) or '') for field in ('title', 'source_title')]
        if any(men_newsletter.is_match(probe, title) for probe in probes for title in titles if title):
            return article
    return None


def removed_story_match(candidate: Candidate, removed_slugs: list[str]) -> str:
    """The slug of a story the editor took down that this candidate is, or ''.

    Matched both ways on the slug's words: the headline must cover most of
    the removed story's words and the removed story most of the headline's.
    Measured 3 Nov 2026 against the 31-slug takedown list and 30 newsletter
    headlines: exactly the four removed duplicates match; a one-way match also
    caught an unrelated missing-person appeal.
    """
    probes = [text for text in (candidate.newsletter_headline, candidate.source_title) if text]
    for slug in removed_slugs:
        words = str(slug).replace('-', ' ')
        if any(men_newsletter.is_match(probe, words) and men_newsletter.is_match(words, probe) for probe in probes):
            return str(slug)
    return ''


def must_cover_block(candidate: Candidate, existing_by_story: dict[str, dict[str, Any]], existing: list[dict[str, Any]],
                     removed_slugs: list[str] | None = None, approved_ids: set[str] | None = None) -> tuple[str, str, str]:
    """(status, reason, article_slug) when a must-cover story is not to be
    written this run; ('', '', '') when it is. Every reason is the real one."""
    if is_non_article_service_page(candidate.source_url):
        return 'rejected', 'matched page is a service or dashboard page, not an article', ''
    candidate.story_key = candidate.story_key or build_story_key(candidate)
    covering = (
        existing_by_story.get(candidate.story_key)
        or existing_article_for_candidate(candidate, existing_by_story)
        or find_covering_article(candidate, existing)
    )
    if covering is not None:
        return 'already_covered', '', str(covering.get('slug') or '')
    # The editor's takedowns are final: a story she removed - a duplicate, or
    # a legal removal - is never re-created by this lane.
    if removed_slugs is None:
        removed_slugs = list(load_story_blocklist().get('slugs', []))
    removed = removed_story_match(candidate, removed_slugs)
    if removed:
        return 'removed_by_editor', f'same story as {removed}, which was taken down with Remove story; not re-created', ''
    # Court and criminal-process stories wait for the editor (4 Nov 2026).
    # approved_ids None means the approvals could not be read: stay held.
    if men_newsletter.is_court_story(candidate.newsletter_headline, candidate.source_title,
                                     candidate.source_summary, candidate.source_body_excerpt):
        if men_newsletter.story_id(candidate.newsletter_headline) not in (approved_ids or set()):
            return 'held_for_editor', 'court or criminal-process reporting: waits for the editor to approve it on /checked', ''
    held = rewrite_ledger_block_reason(candidate)
    if held:
        return 'held', held, ''
    substance = normalise_ws(f'{candidate.source_summary or ""} {candidate.source_body_excerpt or ""}')
    if is_google_wrapper(str(candidate.source_url or '')) and len(substance) < MUST_COVER_MIN_SOURCE_CHARS:
        return 'waiting_for_text', (
            f'Google News link not yet resolved to the MEN article; {len(substance)} characters of source text '
            f'(needs {MUST_COVER_MIN_SOURCE_CHARS}) - retried next run'
        ), ''
    return '', '', ''


def collect_rss_candidates() -> list[Candidate]:
    """Read every configured feed. One feed failing never stops the others.

    feedparser turns most network problems into a "bozo" warning, but not all:
    a server that closes the connection without replying raises
    http.client.RemoteDisconnected straight out of parse(). This loop did not
    catch it, so one bad feed ended the whole collector. Measured 19 October
    2026: from 14:23 UTC, after new school and community feeds were added,
    every run collected 0 items from RSS and Google News ("Remote end closed
    connection without response") instead of the usual 75-140.
    """
    candidates: list[Candidate] = []
    RSS_FEED_FAILURES.clear()
    RSS_FEED_EMPTY.clear()
    google_blocks = 0
    google_skipped = 0
    for source in RSS_SOURCES + google_news_sources():
        if source.get('aggregator') == 'google' and google_blocks >= GOOGLE_NEWS_BLOCK_LIMIT:
            # Google has started answering with block pages. Every further
            # request only deepens the block, so stop for this run and report
            # the shortfall (24 Nov 2026: up to 14 of 60 searches a run blocked).
            google_skipped += 1
            continue
        log.info('Reading RSS: %s', source['name'])
        if source.get('aggregator') == 'google':
            time.sleep(GOOGLE_NEWS_REQUEST_DELAY_SECONDS)
        try:
            if clean_ip_fetch is not None and clean_ip_fetch.covered(source['url'], CLEAN_IP_CONFIG):
                # Through the relay, with Rochdale Daily's own User-Agent.
                relayed = SESSION.get(source['url'], timeout=max(REQUEST_TIMEOUT, 15))
                feed = feedparser.parse(relayed.content)
                feed['status'] = relayed.status_code
                feed['headers'] = {'content-type': relayed.headers.get('content-type', '')}
                feed['href'] = relayed.url
            else:
                feed = feedparser.parse(source['url'], agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
        except Exception as exc:
            RSS_FEED_FAILURES[str(source['name'])] = f'{type(exc).__name__}: {exc}'[:160]
            log.warning('RSS feed failed for %s, skipped: %s', source['name'], exc)
            continue
        if getattr(feed, 'bozo', False):
            log.warning('RSS warning for %s: %s', source['name'], getattr(feed, 'bozo_exception', 'unknown'))
        raw_entry_count = len(feed.entries)
        if source.get('aggregator') == 'google' and getattr(feed, 'bozo', False) and raw_entry_count == 0:
            google_blocks += 1
            RSS_FEED_FAILURES[str(source['name'])] = 'google news block page (not RSS)'
        log.info('Raw entries for %s: %d', source['name'], raw_entry_count)
        if raw_entry_count == 0 and source.get('aggregator') != 'google':
            headers = getattr(feed, 'headers', None) or {}
            RSS_FEED_EMPTY[str(source['name'])] = {
                'url': source['url'],
                'http_status': getattr(feed, 'status', None),
                'content_type': str(headers.get('content-type') or ''),
                'final_url': str(getattr(feed, 'href', '') or ''),
                'bozo': bool(getattr(feed, 'bozo', False)),
                'feed_title': str((getattr(feed, 'feed', None) or {}).get('title') or '')[:120],
            }
            log.warning('Feed returned no items: %s (HTTP %s, %s)', source['name'],
                        RSS_FEED_EMPTY[str(source['name'])]['http_status'],
                        RSS_FEED_EMPTY[str(source['name'])]['content_type'] or 'no content-type')
        for entry in list(feed.entries)[:RSS_ITEMS_PER_SOURCE]:
            source_url = canonicalise_url(str(getattr(entry, 'link', '') or ''))
            source_title = strip_markdown(getattr(entry, 'title', ''))
            summary_html = str(getattr(entry, 'summary', '') or getattr(entry, 'description', '') or '')
            summary = strip_markdown(BeautifulSoup(summary_html, 'lxml').get_text(' ', strip=True))
            published = entry_datetime(entry)
            source_name = source['name']
            entry_source = getattr(entry, 'source', None)
            if isinstance(entry_source, dict):
                source_name = strip_markdown(entry_source.get('title')) or source_name
                entry_source_url = str(entry_source.get('href') or '')
            else:
                entry_source_url = ''
            if source_is_denied(source_name, entry_source_url or source_url):
                log.info('Blocked prohibited source: %s', source_name or source_url)
                continue
            text = f'{source_title} {summary}'
            if not source_url or not source_title or (not is_fresh(published)):
                continue
            if should_drop(text, source_url):
                continue
            locality_source_url = entry_source_url or source_url
            if not location_query_result_allowed(
                text,
                source_name,
                locality_source_url,
                str(source.get('query_location_slug') or ''),
            ):
                continue
            if not source_text_is_local(
                text,
                source_name,
                locality_source_url,
                bool(source.get('trusted_local')),
            ):
                continue
            image_url = rss_image(entry)
            body_excerpt = summary
            if source.get('aggregator') != 'google' and (not source.get('rss_only')) and (not image_url or len(summary) < 100):
                try:
                    meta = page_metadata(source_url)
                    source_title = meta['title'] or source_title
                    summary = meta['description'] or summary
                    image_url = image_url or meta['image']
                    body_excerpt = meta['body_excerpt'] or body_excerpt
                    page_date = parse_datetime(meta['published'])
                    if page_date:
                        published = page_date
                except Exception as exc:
                    log.debug('Metadata fallback failed for %s: %s', source_url, exc)
            if not is_fresh(published):
                continue
            combined = f'{source_title} {summary} {body_excerpt}'
            candidate = Candidate(
                source_name=source_name,
                source_url=source_url,
                source_title=source_title,
                source_summary=summary,
                source_published_at=iso_utc(published),
                area=source_text_area(
                    combined,
                    source['default_area'],
                    source_name,
                    entry_source_url or source_url,
                    bool(source.get('trusted_local')),
                ),
                category=discovery_category(
                    combined,
                    source.get('query_category') or source.get('default_category', 'news'),
                ),
                image_candidate_url=image_url,
                source_body_excerpt=body_excerpt,
                source_kind='publisher_rss' if source.get('rss_only') else 'article',
                discovery_query_label=str(source.get('query_label') or ''),
                searched_location_slug=str(source.get('query_location_slug') or ''),
                searched_location_name=str(source.get('query_location_name') or ''),
                publisher_home_url=entry_source_url,
            )
            if source.get('aggregator') == 'google':
                # Discovery-only: recover the real publisher article + image
                # from the <source> identity instead of the wrapper. Crucially,
                # re-check freshness after resolution because Google's RSS date
                # can describe re-indexing rather than original publication.
                resolved = resolve_google_candidate_to_publisher(candidate)
                if resolved and not is_fresh(parse_datetime(candidate.source_published_at)):
                    log.info(
                        'Rejected Google News result after publisher-date verification: %s | %s',
                        candidate.source_title,
                        candidate.source_url,
                    )
                    continue
            candidates.append(candidate)
    if google_skipped:
        RSS_FEED_FAILURES['Google News'] = f'blocked after {google_blocks} block pages; {google_skipped} searches skipped this run'
        log.warning('Google News blocked this run: %d searches skipped after %d block pages', google_skipped, google_blocks)
    return candidates

def discovery_listing_urls(source: dict[str, Any]) -> list[str]:
    configured = DISCOVERY_LISTING_OVERRIDES.get(source['name'], [])
    page_limit = max(1, int(source.get('page_limit') or DISCOVERY_PAGE_LIMIT))
    if configured:
        return configured[:page_limit]
    listing_urls = source.get('listing_urls') or []
    if listing_urls:
        return [str(url) for url in listing_urls[:page_limit]]
    return [source['url']]

# Discovery takes at most DISCOVERY_LINKS_PER_SOURCE links per source, so links
# to navigation must never use those slots. Measured on 19 Oct 2026: Edgar Wood
# spent every slot on "page1..page12" of its own listing, the Hornets on
# "?page=2..6", Action Together and the AFC Community Trust on "Log in",
# "Cart" and "Book now" (their pattern is "/"), Hopwood Hall and Oulder Hill on
# their listing and category pages - so not one real article was ever opened.
_NAV_SEGMENT_RE = re.compile(
    r'(?:^|/)(?:page/?\d+|category|categories|tag|tags|topic|author|archives?|feed|'
    r'login|log-in|logout|user|users|account|my-account|dashboard|register|signup|sign-up|'
    r'cart|basket|checkout|shop|book-now|booking|donate|subscribe|search|contact|contact-us|'
    r'privacy|privacy-policy|cookies?|cookie-policy|policies|accessibility|terms|sitemap|'
    r'newsletters?|letters-home|vacancies|jobs|careers)(?:/|$)',
    re.IGNORECASE,
)
_PAGINATION_QUERY_RE = re.compile(r'(?:^|&)(?:page|paged|p|pg|start|offset|ccm_paging_p[^=]*|ccm_order_by[^=]*)=', re.IGNORECASE)


def _path_parts(path: str) -> list[str]:
    return [part for part in path.split('/') if part]


def discovery_link_is_navigation(url: str, listing_url: str) -> bool:
    """True for links that lead to listings, pagination, sections or site chrome.

    An article is a page BELOW or BESIDE the listing, never the listing itself,
    one of its ancestors, another page of the same listing, or a utility page.
    """
    link = urlparse(url)
    listing = urlparse(listing_url)
    link_parts = _path_parts(link.path)
    listing_parts = _path_parts(listing.path)
    if not link_parts:
        return True  # the home page
    if link_parts == listing_parts:
        return True  # the listing itself, or a re-sorted / paginated copy of it
    if len(link_parts) < len(listing_parts) and listing_parts[:len(link_parts)] == link_parts:
        return True  # a section above the listing ("/news-and-events/")
    if re.fullmatch(r'page-?\d+', link_parts[-1], re.IGNORECASE):
        return True  # "/news-and-events/page3"
    if _NAV_SEGMENT_RE.search('/' + '/'.join(link_parts) + '/'):
        return True
    if link.query and _PAGINATION_QUERY_RE.search(link.query):
        return True
    return False


def discovery_links(source: dict[str, str]) -> list[str]:
    pattern = re.compile(source['link_pattern'], re.IGNORECASE)
    links: list[str] = []
    seen: set[str] = set()
    for listing_url in discovery_listing_urls(source):
        try:
            final_url, raw_html = fetch_markup(listing_url, render=bool(source.get('render')))
        except Exception as exc:
            log.warning('Discovery page failed for %s (%s): %s', source['name'], listing_url, exc)
            continue
        soup = BeautifulSoup(raw_html, 'lxml')
        for anchor in soup.select(source.get('link_selector', 'a[href]')):
            url = canonicalise_url(urljoin(final_url, anchor['href']))
            if url in seen or domain_of(url) != domain_of(final_url):
                continue
            if source_is_denied(source.get('name', ''), url):
                continue
            if not pattern.search(urlparse(url).path + '?' + urlparse(url).query):
                continue
            if discovery_link_is_navigation(url, final_url):
                continue
            seen.add(url)
            links.append(url)
            if len(links) >= DISCOVERY_LINKS_PER_SOURCE:
                return links
    return links

def _discovery_candidate(source: dict[str, str], url: str) -> Candidate | None:
    if source_is_denied(source.get('name', ''), url):
        return None
    try:
        meta = page_metadata(url, render=bool(source.get('render')))
    except PermissionError as exc:
        log.info('%s', exc)
        return None
    except Exception as exc:
        log.debug('Page metadata failed for %s: %s', url, exc)
        return None
    text = f"{meta['title']} {meta['description']} {meta['body_excerpt']}"
    # Regional organisations can include other towns even on a local listing.
    # Test article text without source-name/domain trust before normal handling.
    if source.get('require_locality_text') and not source_text_is_local(text):
        return None
    trusted_local = bool(source.get('trusted_local'))
    if not meta['title'] or should_drop(text, meta['url']) or (not source_text_is_local(text, source['name'], meta['url'], trusted_local)):
        return None
    source_name_lower = source['name'].lower()
    event_start = parse_datetime(meta.get('event_start'))
    is_event = meta.get('content_type') == 'event' or 'event' in source_name_lower or "what's on" in source_name_lower or ('/events/' in urlparse(url).path.lower())
    if is_event and event_is_current_or_future(event_start):
        published = utc_now()
        source_kind = 'event'
        category = 'events'
    else:
        published = parse_datetime(meta.get('published'))
        source_kind = 'article'
        detected_category = categorise(text)
        category = detected_category if detected_category != 'news' else source.get('default_category', 'news')
        if not is_fresh(published):
            if source_name_lower in LIVE_SOURCE_NAMES and len(text) >= 80:
                published = utc_now()
                source_kind = 'live'
            else:
                return None
    return Candidate(source_name=source['name'], source_url=meta['url'], source_title=meta['title'], source_summary=meta['description'] or meta['body_excerpt'][:900], source_published_at=iso_utc(published), area=source_text_area(text, source['default_area'], source['name'], meta['url'], trusted_local), category=category, image_candidate_url=meta['image'], source_body_excerpt=meta['body_excerpt'], event_start_at=iso_utc(event_start) if event_start else '', event_end_at=meta.get('event_end', ''), event_location=meta.get('event_location', ''), source_kind=source_kind)

def collect_discovery_candidates() -> list[Candidate]:
    # Link gathering runs in parallel. It used to be a serial loop over every
    # entry in DISCOVERY_PAGES, and with 44 sources at up to DISCOVERY_PAGE_LIMIT
    # listing pages each that is ~130 sequential HTTP fetches before a single
    # article is considered. On the 15-minute schedule that alone consumed the
    # run budget and the job was killed mid-discovery, so the run published
    # nothing at all. The per-URL fetching below was already threaded; only this
    # outer loop was not.
    sources = [
        source
        for source in DISCOVERY_PAGES
        if not source_is_denied(source.get('name', ''), source.get('url', ''))
    ]
    jobs: list[tuple[dict[str, str], str]] = []
    with ThreadPoolExecutor(max_workers=max(1, DISCOVERY_LINK_WORKERS)) as executor:
        link_futures = {executor.submit(discovery_links, source): source for source in sources}
        for future in as_completed(link_futures):
            source = link_futures[future]
            try:
                urls = future.result()
            except Exception as exc:
                log.warning('Discovery link gathering failed for %s: %s', source.get('name', ''), exc)
                continue
            log.info('Discovering pages: %s (%d links)', source.get('name', ''), len(urls))
            jobs.extend((source, url) for url in urls)
    candidates: list[Candidate] = []
    with ThreadPoolExecutor(max_workers=max(1, DISCOVERY_WORKERS)) as executor:
        future_map = {executor.submit(_discovery_candidate, source, url): (source['name'], url) for source, url in jobs}
        for future in as_completed(future_map):
            try:
                candidate = future.result()
            except Exception as exc:
                source_name, url = future_map[future]
                log.debug('Discovery worker failed for %s %s: %s', source_name, url, exc)
                continue
            if candidate:
                candidates.append(candidate)
    return candidates

def _embedded_external_url(raw_url: str, base_url: str) -> str:
    """Return a direct external URL from an aggregator anchor where possible."""
    absolute = urljoin(base_url, raw_url)
    parsed = urlparse(absolute)
    query = urllib.parse.parse_qs(parsed.query)
    for key in ('url', 'u', 'target', 'destination', 'redirect', 'redirect_url'):
        values = query.get(key) or []
        for value in values:
            decoded = urllib.parse.unquote(str(value))
            if decoded.startswith(('http://', 'https://')):
                return canonicalise_url(decoded)
    return canonicalise_url(absolute)

def aggregator_outbound_links(source: dict[str, Any]) -> list[str]:
    try:
        final_url, raw_html = fetch_html(source['url'])
    except Exception as exc:
        log.warning('Aggregator page failed for %s: %s', source['name'], exc)
        return []
    aggregator_domain = domain_of(final_url)
    links: list[str] = []
    seen: set[str] = set()
    soup = BeautifulSoup(raw_html, 'lxml')
    max_links = max(1, int(source.get('max_links') or 30))
    for anchor in soup.find_all('a', href=True):
        url = _embedded_external_url(str(anchor.get('href') or ''), final_url)
        domain = domain_of(url)
        if not url.startswith(('http://', 'https://')) or not domain or domain == aggregator_domain or (domain in {'facebook.com', 'x.com', 'twitter.com', 'instagram.com'}) or source_is_denied('', url) or (url in seen):
            continue
        seen.add(url)
        links.append(url)
        if len(links) >= max_links:
            break
    return links

def _publisher_name_for_url(url: str) -> str:
    domain = domain_of(url)
    stem = domain.split('.')[0].replace('-', ' ').strip()
    return stem.title() if stem else domain

def collect_aggregator_candidates() -> list[Candidate]:
    """Use NewsNow/Ground News only to discover original publisher pages."""
    jobs: list[tuple[dict[str, Any], str]] = []
    for aggregator in AGGREGATOR_PAGES:
        log.info('Discovering outbound publisher links: %s', aggregator['name'])
        for url in aggregator_outbound_links(aggregator):
            source = {'name': _publisher_name_for_url(url), 'url': url, 'default_area': aggregator.get('default_area', 'rochdale'), 'default_category': aggregator.get('default_category', 'news'), 'trusted_local': False}
            jobs.append((source, url))
    candidates: list[Candidate] = []
    with ThreadPoolExecutor(max_workers=max(1, DISCOVERY_WORKERS)) as executor:
        future_map = {executor.submit(_discovery_candidate, source, url): url for source, url in jobs}
        for future in as_completed(future_map):
            try:
                candidate = future.result()
            except Exception as exc:
                log.debug('Aggregator outbound worker failed for %s: %s', future_map[future], exc)
                continue
            if candidate:
                candidate.source_kind = 'aggregator_discovered_article'
                candidates.append(candidate)
    return candidates

def collect_live_page_candidates() -> list[Candidate]:
    candidates: list[Candidate] = []
    for source in LIVE_PAGE_SOURCES:
        if source_is_denied(source['name'], source['url']):
            continue
        try:
            final_url, raw_html = fetch_html(source['url'])
        except Exception as exc:
            log.warning('Live page failed for %s: %s', source['name'], exc)
            continue
        soup = BeautifulSoup(raw_html, 'lxml')
        blocks: list[str] = []
        seen_blocks: set[str] = set()
        trusted_local = bool(source.get('trusted_local'))
        max_blocks = max(1, int(source.get('max_blocks') or 12))
        if source.get('whole_page'):
            main_node = soup.select_one('main') or soup.body or soup
            whole_text = normalise_ws(main_node.get_text(' ', strip=True))
            if len(whole_text) >= 45:
                blocks.append(whole_text[:5000])
        else:
            for node in soup.select('article, li, section, .alert, .travel-alert, .service-update, main p'):
                block_text = normalise_ws(node.get_text(' ', strip=True))
                if len(block_text) < 45:
                    continue
                if not source_text_is_local(block_text, source['name'], final_url, trusted_local):
                    continue
                key = block_text.lower()[:240]
                if key in seen_blocks:
                    continue
                seen_blocks.add(key)
                blocks.append(block_text)
                if len(blocks) >= max_blocks:
                    break
        for block in blocks[:max_blocks]:
            if not source_text_is_local(block, source['name'], final_url, trusted_local):
                continue
            # A live traffic block with no concrete incident (no road, closure,
            # collision, queue...) is the page's standing furniture on a quiet
            # day. Publishing it produces an article that announces incidents
            # and names none. Drop it: no incidents means no traffic story, not
            # a hollow one. Only applied to the traffic source; transport and
            # weather live blocks carry different, legitimate vocabulary.
            if source.get('category') == 'traffic' and not TRAFFIC_INCIDENT_SUBSTANCE_RE.search(block):
                log.info('Traffic live block has no concrete incident; skipped as boilerplate: %s', block[:80])
                continue
            area = source_text_area(block, source['default_area'], source['name'], final_url, trusted_local)
            if not area:
                continue
            short = normalise_ws(str(source.get('title') or ''))
            if not short:
                short = block[:145].rsplit(' ', 1)[0]
            candidates.append(Candidate(source_name=source['name'], source_url=f'{canonicalise_url(final_url)}#live-{stable_id(block)}', source_title=short[:160], source_summary=block[:1000], source_published_at=iso_utc(utc_now()), area=area, category=live_category(block, source['category']), source_body_excerpt=block[:3500], source_kind='live'))
    return candidates

def extract_future_event_date(text: str) -> str:
    """
    Extract a likely future event date from visible Facebook event-card text.

    Facebook's discovery UI changes frequently, so this is intentionally
    conservative. It returns an empty string if no plausible date is found.
    """
    cleaned = normalise_ws(text)
    if not cleaned:
        return ''
    try:
        matches = search_dates(cleaned, languages=['en'], settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': utc_now(), 'RETURN_AS_TIMEZONE_AWARE': True, 'TIMEZONE': 'Europe/London', 'TO_TIMEZONE': 'UTC'}) or []
    except Exception:
        return ''
    for matched_text, value in matches[:5]:
        if value is None:
            continue
        value_utc = value.astimezone(timezone.utc)
        if utc_now() - timedelta(hours=12) <= value_utc <= utc_now() + timedelta(days=550):
            return iso_utc(value_utc)
    return ''

def clean_facebook_event_title(value: str) -> str:
    title = strip_markdown(value)
    title = re.sub('^(?:Facebook|Events?|Interested|Going|Share)\\s*[-:|]\\s*', '', title, flags=re.IGNORECASE)
    return title[:180]

def collect_facebook_event_discovery_candidates() -> list[Candidate]:
    """
    Read the exact Rochdale Facebook Events discovery page supplied by the
    publisher using a logged-out public browser session.

    The collector does not bypass a login wall, use private groups, inject
    cookies or defeat anti-bot controls. If Facebook does not expose the
    discovery page publicly during a run, it logs the limitation and returns
    no events.

    Event cover-image URLs are recorded as source-image candidates. They are
    not automatically republished unless FACEBOOK_EVENT_IMAGE_REUSE=true,
    because public visibility does not itself grant copyright permission.
    """
    if not FACEBOOK_EVENTS_BROWSER_ENABLED:
        log.info('Facebook Events browser collection skipped on this frequent run; the hourly browser-enabled run will collect it.')
        return []
    if not FACEBOOK_EVENTS_DISCOVERY_URL:
        return []
    log.info('Reading Facebook Events discovery source: %s', FACEBOOK_EVENTS_DISCOVERY_URL)
    raw_cards: list[dict[str, str]] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=['--disable-dev-shm-usage', '--no-sandbox', '--disable-blink-features=AutomationControlled'])
            context = browser.new_context(locale='en-GB', timezone_id='Europe/London', viewport={'width': 1440, 'height': 1100}, user_agent=SESSION.headers['User-Agent'])
            page = context.new_page()
            page.set_default_timeout(FACEBOOK_EVENTS_BROWSER_TIMEOUT_MS)
            try:
                page.goto(FACEBOOK_EVENTS_DISCOVERY_URL, wait_until='domcontentloaded', timeout=FACEBOOK_EVENTS_BROWSER_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                log.warning('Facebook Events discovery page timed out during initial load.')
            for label in ('Allow all cookies', 'Decline optional cookies', 'Only allow essential cookies', 'Close', 'Not now'):
                try:
                    button = page.get_by_role('button', name=re.compile(label, re.I))
                    if button.count():
                        button.first.click(timeout=1500)
                except Exception:
                    pass
            page.wait_for_timeout(3500)
            for _ in range(4):
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(900)
            body_text = normalise_ws(page.locator('body').inner_text(timeout=5000))
            if re.search('\\blog in\\b|\\bsign up\\b', body_text, flags=re.IGNORECASE):
                log.info('Facebook displayed a login prompt; checking for public event cards.')
            raw_cards = page.evaluate('\n                () => {\n                  const results = [];\n                  const seen = new Set();\n                  const links = Array.from(document.querySelectorAll(\'a[href*="/events/"]\'));\n\n                  for (const link of links) {\n                    const rawHref = link.href || link.getAttribute(\'href\') || \'\';\n                    const match = rawHref.match(/facebook\\.com\\/events\\/(\\d+)/i);\n                    if (!match) continue;\n\n                    const eventUrl = `https://www.facebook.com/events/${match[1]}/`;\n                    if (seen.has(eventUrl)) continue;\n                    seen.add(eventUrl);\n\n                    let card = link.closest(\'[role="article"]\');\n                    if (!card) {\n                      let current = link;\n                      for (let depth = 0; depth < 7 && current; depth += 1) {\n                        if (current.querySelector && current.querySelector(\'img\')) {\n                          card = current;\n                        }\n                        current = current.parentElement;\n                      }\n                    }\n                    card = card || link.parentElement || link;\n\n                    const text = (card.innerText || link.innerText || \'\').trim();\n                    const aria = (link.getAttribute(\'aria-label\') || \'\').trim();\n                    const image = card.querySelector ? card.querySelector(\'img[src]\') : null;\n                    const title =\n                      aria ||\n                      (link.innerText || \'\').trim() ||\n                      (text.split(\'\\n\').find(line => line.trim().length > 3) || \'\');\n\n                    results.push({\n                      url: eventUrl,\n                      title,\n                      text,\n                      image: image ? (image.currentSrc || image.src || \'\') : \'\',\n                    });\n\n                    if (results.length >= 40) break;\n                  }\n                  return results;\n                }\n                ')
            context.close()
            browser.close()
    except Exception as exc:
        log.warning('Facebook Events browser collector unavailable: %s', exc)
        return []
    if not raw_cards:
        log.warning('No public event cards were exposed by the supplied Facebook Events page. The source remains configured and will be retried on the next run.')
        return []
    candidates: list[Candidate] = []
    seen_urls: set[str] = set()
    for card in raw_cards:
        event_url = canonicalise_url(card.get('url', ''))
        if not event_url or event_url in seen_urls:
            continue
        seen_urls.add(event_url)
        visible_text = strip_markdown(card.get('text', ''))
        title = clean_facebook_event_title(card.get('title', ''))
        if not title or len(title) < 4:
            lines = [normalise_ws(line) for line in str(card.get('text', '')).splitlines()]
            title = next((line for line in lines if len(line) >= 4), '')
            title = clean_facebook_event_title(title)
        if not title:
            continue
        combined = f'{title} {visible_text}'
        if not source_text_is_local(combined, 'Facebook Events — Rochdale discovery', event_url, True):
            continue
        event_start = extract_future_event_date(visible_text)
        image_url = str(card.get('image') or '').strip()
        summary_parts = [visible_text]
        if event_start:
            summary_parts.append(f'Structured event start: {event_start}')
        summary = normalise_ws(' '.join(summary_parts))[:1600]
        candidates.append(Candidate(source_name='Facebook Events — Rochdale discovery', source_url=event_url, source_title=title, source_summary=summary, source_published_at=iso_utc(utc_now()), area=detect_area(combined, 'rochdale', 'Facebook Events — Rochdale discovery', event_url), category='events', image_candidate_url=image_url, source_body_excerpt=visible_text[:4000], event_start_at=event_start, event_location='Rochdale area', source_kind='event'))
        if len(candidates) >= FACEBOOK_EVENTS_MAX:
            break
    log.info('Facebook Events discovery collected %d public event listings.', len(candidates))
    return candidates
SOCIAL_STOPWORDS = {'about', 'after', 'again', 'against', 'been', 'before', 'being', 'between', 'could', 'from', 'have', 'into', 'local', 'more', 'news', 'people', 'rochdale', 'said', 'that', 'their', 'there', 'these', 'they', 'this', 'today', 'under', 'what', 'when', 'where', 'which', 'with', 'would', 'your', 'heywood', 'middleton', 'littleborough'}
SOCIAL_UNSAFE_PATTERNS = ['\\b(name and shame|paedophile|pedophile|rapist|murderer|terrorist)\\b', '\\b(he did it|she did it|they did it|definitely guilty|must be guilty)\\b', '\\bI know who\\b|\\bthe suspect is\\b|\\bthe offender is\\b', '\\bkill (?:him|her|them)\\b|\\bdeserves to die\\b']
URL_RE = re.compile('https?://\\S+|www\\.\\S+', re.IGNORECASE)
EMAIL_RE = re.compile('\\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}\\b', re.IGNORECASE)
PHONE_RE = re.compile('(?<!\\d)(?:\\+?44\\s?|0)\\d(?:[\\s()-]*\\d){8,12}(?!\\d)')
_FACEBOOK_SOCIAL_CACHE: list[dict[str, Any]] | None = None
_X_SOCIAL_CACHE: list[dict[str, Any]] | None = None

def participant_digest(platform: str, identifier: str) -> str:
    raw = f'{platform}:{identifier}'.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]

def sanitise_social_text(value: Any) -> str:
    text = strip_markdown(value)
    text = URL_RE.sub('', text)
    text = EMAIL_RE.sub('', text)
    text = PHONE_RE.sub('', text)
    text = POSTCODE_RE.sub('the local area', text)
    text = ADDRESS_RE.sub('a local location', text)
    text = re.sub('(?<!\\w)@[A-Za-z0-9_]{1,30}', '', text)
    text = re.sub('\\s+', ' ', text).strip()
    return text[:700]

def public_reaction_is_usable(text: str) -> bool:
    if len(text) < 18:
        return False
    return not any((re.search(pattern, text, flags=re.IGNORECASE) for pattern in SOCIAL_UNSAFE_PATTERNS))

def social_tokens(value: str) -> set[str]:
    return {token for token in re.findall('[a-z0-9]+', value.lower()) if len(token) >= 4 and token not in SOCIAL_STOPWORDS}

def social_record_score(candidate: Candidate, record: dict[str, Any]) -> float:
    candidate_text = f'{candidate.source_title} {candidate.source_summary} {candidate.source_body_excerpt[:1200]}'
    record_text = f"{record.get('parent_text', '')} {record.get('text', '')}"
    candidate_tokens = social_tokens(candidate_text)
    record_tokens = social_tokens(record_text)
    if not candidate_tokens or not record_tokens:
        return 0.0
    overlap = candidate_tokens & record_tokens
    if len(overlap) < 2:
        return 0.0
    score = len(overlap) / max(4, min(len(candidate_tokens), len(record_tokens)))
    candidate_url = canonicalise_url(candidate.source_url)
    for related_url in record.get('related_urls', []) or []:
        if canonicalise_url(str(related_url)) == candidate_url:
            score += 2.0
    if record.get('official'):
        score += 0.12
    if record.get('parent_url') == candidate_url:
        score += 2.0
    return score

def today_start_utc() -> str:
    now_local = utc_now().astimezone(UK_TZ)
    start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return iso_utc(start_local.astimezone(timezone.utc))

def collect_x_social_records() -> list[dict[str, Any]]:
    global _X_SOCIAL_CACHE
    if _X_SOCIAL_CACHE is not None:
        return _X_SOCIAL_CACHE
    if not SOCIAL_CONTEXT_ENABLED or not X_BEARER_TOKEN:
        log.info('X social correlation inactive: add the X_BEARER_TOKEN GitHub secret.')
        _X_SOCIAL_CACHE = []
        return _X_SOCIAL_CACHE
    records_by_id: dict[str, dict[str, Any]] = {}
    headers = {'Authorization': f'Bearer {X_BEARER_TOKEN}'}
    for query in X_SEARCH_QUERIES:
        params = {'query': query, 'start_time': today_start_utc(), 'max_results': X_RECENT_SEARCH_MAX, 'tweet.fields': 'created_at,author_id,conversation_id,in_reply_to_user_id,public_metrics,referenced_tweets,entities,lang', 'expansions': 'author_id', 'user.fields': 'username,name,verified,protected'}
        try:
            response = SESSION.get(f'{X_API_BASE}/tweets/search/recent', headers=headers, params=params, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            log.warning('X recent-search query failed: %s', exc)
            continue
        users = {str(user.get('id')): user for user in payload.get('includes', {}).get('users', [])}
        for post in payload.get('data', []) or []:
            post_id = str(post.get('id') or '')
            text = sanitise_social_text(post.get('text', ''))
            created = parse_datetime(post.get('created_at'))
            if not post_id or not text or (not is_fresh(created)):
                continue
            user = users.get(str(post.get('author_id') or ''), {})
            username = str(user.get('username') or '').lstrip('@')
            username_lower = username.lower()
            official = username_lower in OFFICIAL_X_HANDLES
            trusted_local_handle = username_lower == 'gmprochdale'
            post_url = f'https://x.com/{username}/status/{post_id}' if username else f'https://x.com/i/web/status/{post_id}'
            source_name = OFFICIAL_X_HANDLES.get(username_lower) if official else 'X public post'
            if not source_text_is_local(text, str(source_name or ''), post_url, trusted_local_handle):
                continue
            referenced = post.get('referenced_tweets') or []
            is_reply = any((str(item.get('type')) == 'replied_to' for item in referenced if isinstance(item, dict)))
            related_urls = []
            for url_item in (post.get('entities') or {}).get('urls', []) or []:
                expanded = url_item.get('expanded_url') or url_item.get('unwound_url') or url_item.get('url')
                if expanded:
                    related_urls.append(str(expanded))
            metrics = post.get('public_metrics') or {}
            records_by_id[post_id] = {'record_id': f'x:{post_id}', 'platform': 'x', 'kind': 'reply' if is_reply else 'post', 'official': official, 'source_name': OFFICIAL_X_HANDLES.get(username_lower) if official else 'Public X discussion', 'trusted_local': trusted_local_handle, 'publish_as_source': official, 'text': text, 'created_at': iso_utc(created), 'url': post_url, 'parent_url': '', 'parent_text': '', 'conversation_id': str(post.get('conversation_id') or ''), 'participant_hash': participant_digest('x', str(post.get('author_id') or post_id)), 'related_urls': related_urls, 'engagement': int(metrics.get('like_count') or 0) + int(metrics.get('reply_count') or 0) + int(metrics.get('retweet_count') or 0)}
    for record in records_by_id.values():
        conversation_id = record.get('conversation_id')
        parent = records_by_id.get(str(conversation_id))
        if record.get('kind') == 'reply' and parent:
            record['parent_text'] = parent.get('text', '')
            record['parent_url'] = parent.get('url', '')
    _X_SOCIAL_CACHE = list(records_by_id.values())
    log.info('X social records collected: %d', len(_X_SOCIAL_CACHE))
    return _X_SOCIAL_CACHE

def collect_facebook_social_records() -> list[dict[str, Any]]:
    global _FACEBOOK_SOCIAL_CACHE
    if _FACEBOOK_SOCIAL_CACHE is not None:
        return _FACEBOOK_SOCIAL_CACHE
    if not SOCIAL_CONTEXT_ENABLED or not FACEBOOK_PAGE_ACCESS_TOKEN:
        log.info('Facebook comment correlation inactive: add the FACEBOOK_PAGE_ACCESS_TOKEN secret with the required Page access.')
        _FACEBOOK_SOCIAL_CACHE = []
        return _FACEBOOK_SOCIAL_CACHE
    records: list[dict[str, Any]] = []
    for page in PUBLIC_FACEBOOK_PAGES:
        handle = str(page['handle']).strip('/')
        endpoint = f'https://graph.facebook.com/{FACEBOOK_GRAPH_VERSION}/{handle}/posts'
        params = {'access_token': FACEBOOK_PAGE_ACCESS_TOKEN, 'fields': 'id,message,created_time,permalink_url,full_picture', 'limit': '30'}
        try:
            response = SESSION.get(endpoint, params=params, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            log.warning('Facebook Page source unavailable for %s: %s', page['name'], exc)
            continue
        for post in payload.get('data', []) or []:
            post_id = str(post.get('id') or '')
            message = sanitise_social_text(post.get('message', ''))
            created = parse_datetime(post.get('created_time'))
            permalink = canonicalise_url(str(post.get('permalink_url') or ''))
            if not post_id or not message or (not is_fresh(created)):
                continue
            trusted_local = bool(page.get('trusted_local'))
            if should_drop(message, permalink) or not source_text_is_local(message, page['name'], permalink, trusted_local):
                continue
            records.append({'record_id': f'facebook-post:{post_id}', 'platform': 'facebook', 'kind': 'official_post', 'official': bool(page.get('official', True)), 'publish_as_source': bool(page.get('publish_as_source', page.get('official', True))), 'trusted_local': trusted_local, 'source_name': page['name'], 'text': message, 'created_at': iso_utc(created), 'url': permalink, 'parent_url': '', 'parent_text': '', 'participant_hash': participant_digest('facebook-page', handle.lower()), 'related_urls': [permalink] if permalink else [], 'engagement': 0, 'image': str(post.get('full_picture') or '')})
            if not FACEBOOK_COMMENTS_ENABLED:
                continue
            comment_endpoint = f'https://graph.facebook.com/{FACEBOOK_GRAPH_VERSION}/{post_id}/comments'
            comment_params = {'access_token': FACEBOOK_PAGE_ACCESS_TOKEN, 'fields': 'id,message,created_time,like_count,comment_count,from{id}', 'filter': 'stream', 'limit': '100'}
            try:
                comment_response = SESSION.get(comment_endpoint, params=comment_params, timeout=REQUEST_TIMEOUT)
                comment_response.raise_for_status()
                comments = comment_response.json().get('data', []) or []
            except Exception as exc:
                log.info('Facebook comments unavailable for post %s: %s', post_id, exc)
                comments = []
            for comment in comments:
                comment_id = str(comment.get('id') or '')
                comment_text = sanitise_social_text(comment.get('message', ''))
                comment_created = parse_datetime(comment.get('created_time'))
                if not comment_id or not comment_text or (not is_fresh(comment_created)) or (not public_reaction_is_usable(comment_text)):
                    continue
                from_id = str((comment.get('from') or {}).get('id') or comment_id)
                records.append({'record_id': f'facebook-comment:{comment_id}', 'platform': 'facebook', 'kind': 'public_comment', 'official': False, 'source_name': 'Public Facebook comments', 'text': comment_text, 'created_at': iso_utc(comment_created), 'url': permalink, 'parent_url': permalink, 'parent_text': message, 'participant_hash': participant_digest('facebook', from_id), 'related_urls': [permalink] if permalink else [], 'engagement': int(comment.get('like_count') or 0) + int(comment.get('comment_count') or 0)})
    _FACEBOOK_SOCIAL_CACHE = records
    log.info('Facebook social records collected: %d', len(records))
    return records

def official_social_records_to_candidates(records: list[dict[str, Any]]) -> list[Candidate]:
    candidates: list[Candidate] = []
    for record in records:
        if not (record.get('official') or record.get('publish_as_source')):
            continue
        text = sanitise_social_text(record.get('text', ''))
        created = parse_datetime(record.get('created_at'))
        url = canonicalise_url(str(record.get('url') or ''))
        if not text or not url or (not is_fresh(created)):
            continue
        title = text.split('.')[0].strip()
        if len(title) < 35:
            title = text[:155].rsplit(' ', 1)[0]
        candidates.append(Candidate(source_name=str(record.get('source_name') or 'Official social update'), source_url=url, source_title=title[:160], source_summary=text[:1000], source_published_at=iso_utc(created), area=source_text_area(text, 'rochdale', str(record.get('source_name') or ''), url, bool(record.get('trusted_local'))), category=categorise(text), image_candidate_url=str(record.get('image') or ''), source_body_excerpt=text[:3500], source_kind='official_social'))
    return candidates

def correlate_social_context(candidates: list[Candidate], records: list[dict[str, Any]]) -> None:
    if not SOCIAL_CONTEXT_ENABLED or not records:
        return
    for candidate in candidates:
        source_text = f'{candidate.source_title} {candidate.source_summary} {candidate.source_body_excerpt}'
        sensitive = is_sensitive(source_text, candidate.category)
        scored = []
        for record in records:
            score = social_record_score(candidate, record)
            if score > 0:
                scored.append((score, record))
        scored.sort(key=lambda item: (item[0], int(item[1].get('engagement') or 0)), reverse=True)
        official_updates = []
        public_reactions = []
        seen_official_urls = set()
        seen_participants = set()
        for score, record in scored:
            if record.get('official'):
                url = str(record.get('url') or '')
                if url in seen_official_urls:
                    continue
                seen_official_urls.add(url)
                official_updates.append({'platform': record.get('platform'), 'kind': 'official_update', 'source_name': record.get('source_name'), 'text': sanitise_social_text(record.get('text', '')), 'url': url, 'score': round(score, 3)})
                if len(official_updates) >= SOCIAL_MAX_OFFICIAL_UPDATES:
                    continue
            elif not sensitive and record.get('kind') in {'public_comment', 'reply', 'post'}:
                participant = str(record.get('participant_hash') or '')
                if not participant or participant in seen_participants:
                    continue
                text = sanitise_social_text(record.get('text', ''))
                if not public_reaction_is_usable(text):
                    continue
                seen_participants.add(participant)
                public_reactions.append({'platform': record.get('platform'), 'kind': 'public_reaction', 'text': text, 'score': round(score, 3)})
                if len(public_reactions) >= SOCIAL_MAX_PUBLIC_REACTIONS:
                    continue
        if len(public_reactions) < SOCIAL_MIN_PUBLIC_REACTIONS:
            public_reactions = []
        for item in official_updates:
            if item['url'] and all((existing.get('url') != item['url'] for existing in candidate.related_sources)):
                candidate.related_sources.append({'name': item['source_name'], 'url': item['url'], 'title': item['text'][:160], 'summary': item['text'][:900], 'published_at': '', 'source_kind': 'official_social'})
        candidate.social_context = official_updates + public_reactions

def collect_facebook_candidates() -> list[Candidate]:
    return official_social_records_to_candidates(collect_facebook_social_records())

def collect_x_candidates() -> list[Candidate]:
    return official_social_records_to_candidates(collect_x_social_records())

def collect_gmp_email_candidates(now: datetime | None = None, root: Path | None = None) -> list[Candidate]:
    """GMP press releases emailed to news@, marked for immediate release,
    that concern the borough (gmp_email.py has the editor's rule and the
    place test; GMP covers all ten Greater Manchester boroughs)."""
    import gmp_email
    now = now or utc_now()
    root = root or Path(__file__).resolve().parents[1]
    candidates: list[Candidate] = []
    skipped = 0
    for release in gmp_email.find_releases(root, now):
        combined = f"{release['title']}\n{release['text']}"
        if not gmp_email.concerns_borough(combined):
            skipped += 1
            continue
        candidates.append(Candidate(
            source_name=gmp_email.SOURCE_NAME,
            source_url=release['source_url'],
            source_title=release['title'][:160],
            source_summary=release['text'][:1000],
            source_published_at=release['sent_at'],
            area=source_text_area(combined, 'rochdale', gmp_email.SOURCE_NAME, release['source_url'], True) or 'rochdale',
            category=categorise(combined),
            source_body_excerpt=release['text'][:3500],
            source_kind='press_release',
        ))
    log.info('GMP emailed press releases: %d for immediate release about the borough, %d about elsewhere skipped',
             len(candidates), skipped)
    return candidates

def collect_environment_agency_flood_candidates() -> list[Candidate]:
    """
    Fetch active flood alerts/warnings within 25 km of central Rochdale using
    the Environment Agency real-time flood-monitoring API.
    """
    endpoint = 'https://environment.data.gov.uk/flood-monitoring/id/floods'
    params = {'lat': '53.6097', 'long': '-2.1561', 'dist': '25'}
    try:
        response = SESSION.get(endpoint, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        log.warning('Environment Agency flood feed unavailable: %s', exc)
        return []
    candidates: list[Candidate] = []
    for item in payload.get('items', []):
        severity_level = int(item.get('severityLevel') or 4)
        if severity_level >= 4:
            continue
        changed = parse_datetime(item.get('timeMessageChanged') or item.get('timeSeverityChanged') or item.get('timeRaised')) or utc_now()
        area_name = strip_markdown(item.get('eaAreaName') or item.get('description') or item.get('floodArea', {}).get('label') or 'Rochdale flood alert')
        message = strip_markdown(item.get('message') or item.get('description') or '')
        title = f"{item.get('severity', 'Flood alert')}: {area_name}"
        # The API record is JSON, which the evidence guard cannot read. The
        # Environment Agency publishes the same warning as an ordinary page.
        flood_area = re.sub(r'[^A-Za-z0-9]', '', str(item.get('floodAreaID') or ''))
        if flood_area:
            source_url = f'https://check-for-flooding.service.gov.uk/target-area/{flood_area}#{changed.strftime("%Y%m%dT%H%M")}'
        else:
            source_url = str(item.get('@id') or endpoint).replace('http://', 'https://')
        text = f'{title} {message}'
        if not is_local(text, 'Environment Agency flood-monitoring API', source_url):
            continue
        detected_area = detect_area(text)
        if not detected_area:
            continue
        candidates.append(Candidate(source_name='Environment Agency flood-monitoring API', source_url=source_url, source_title=title[:160], source_summary=message[:900], source_published_at=iso_utc(changed), area=detected_area, category='environment', source_body_excerpt=message[:3500]))
    return candidates

REGISTER_STATE_FILE = ROOT / 'reports' / 'register_state.json'

def collect_register_candidates() -> list[Candidate]:
    """Fresh inspection reports from the public registers, as candidates.

    Ofsted's Rochdale listing (local authority 354) works unauthenticated and
    is fully crawlable; CQC activates only when the free CQC_SUBSCRIPTION_KEY
    secret exists. Each record's source_url is the provider's own report page,
    which the pipeline fetches and grounds the rewrite on -- this collector
    only notices that a report exists. register_watch.py enforces the
    safeguarding rule: providers Ofsted itself anonymises (children's homes,
    childminders) are never emitted, not even as a URN.
    """
    if os.getenv('REGISTER_WATCH_ENABLED', 'true').lower() != 'true':
        return []
    seen = register_load_state(REGISTER_STATE_FILE)
    records: list[dict[str, Any]] = []
    try:
        records.extend(register_ofsted_candidates(SESSION.get, seen_urns=seen))
    except Exception as exc:
        log.warning('Ofsted register unavailable: %s', exc)
    try:
        records.extend(register_cqc_candidates(SESSION.get, seen_reports=seen))
    except Exception as exc:
        log.warning('CQC register unavailable: %s', exc)
    candidates: list[Candidate] = []
    for record in records:
        candidates.append(Candidate(
            source_name=record['source_name'],
            source_url=record['source_url'],
            source_title=record['source_title'],
            source_summary=record['source_summary'],
            source_published_at=record['source_published_at'],
            area=record['area'],
            category=record['category'],
            source_body_excerpt=record['source_summary'],
            source_kind='inspection_register',
        ))
        if record.get('register_urn'):
            seen.add(str(record['register_urn']))
    if candidates:
        try:
            register_save_state(REGISTER_STATE_FILE, seen)
        except Exception as exc:
            log.warning('register state could not be saved: %s', exc)
    return candidates

PRIMARY_DATA_STATE_FILE = ROOT / 'reports' / 'primary_data_state.json'
PRIMARY_DATA_REPORT: dict[str, Any] = {}

def collect_primary_data_candidates() -> list[Candidate]:
    """Official records on a rota: roadworks, insolvency notices, written answers, GMCA decisions, ONS housing.

    primary_data.py decides which sources are due and how many stories each
    may offer today; this wrapper only turns its records into candidates and
    keeps the state file. Each record's source_url is an official page on an
    approved host, which the pipeline fetches, rewrites from and fact-checks
    against. The per-source report is written to scraper_status.json so a
    source that stops yielding is visible, not silent.
    """
    PRIMARY_DATA_REPORT.clear()
    if os.getenv('PRIMARY_DATA_ENABLED', 'true').lower() != 'true':
        PRIMARY_DATA_REPORT['status'] = 'disabled'
        return []
    state = primary_data.load_state(PRIMARY_DATA_STATE_FILE)
    records, report = primary_data.collect(SESSION.get, state, utc_now())
    PRIMARY_DATA_REPORT.update(report)
    try:
        primary_data.save_state(PRIMARY_DATA_STATE_FILE, state)
    except Exception as exc:
        log.warning('primary data state could not be saved: %s', exc)
    candidates: list[Candidate] = []
    for record in records:
        area = record['area'] if record['area'] in AREA_KEYWORDS else 'rochdale'
        category = record['category'] if record['category'] in PUBLISHED_CATEGORIES else 'news'
        candidates.append(Candidate(
            source_name=record['source_name'],
            source_url=record['source_url'],
            source_title=record['source_title'],
            source_summary=record['source_summary'],
            source_published_at=record['source_published_at'],
            area=area,
            category=category,
            source_body_excerpt=record['source_summary'],
            source_kind='primary_data',
        ))
    return candidates

FOOD_HYGIENE_STATE_FILE = ROOT / 'reports' / 'food_hygiene_state.json'
FOOD_HYGIENE_REPORT: dict[str, Any] = {}

def _food_hygiene_published_urls() -> set[str]:
    """Source URLs already published, the only proof a rating story went out."""
    urls: set[str] = set()
    try:
        records = json.loads((ROOT / 'articles.json').read_text(encoding='utf-8'))
    except Exception as exc:
        log.warning('food hygiene: articles.json unreadable, nothing confirmed this run: %s', exc)
        return urls
    if isinstance(records, dict):
        records = records.get('articles', [])
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        for url in [record.get('source_url')] + list(record.get('source_urls') or []):
            if isinstance(url, str) and url.startswith('https://ratings.food.gov.uk/business/'):
                urls.add(url)
    return urls

def _food_hygiene_area(address: str) -> str:
    area = detect_area(address, '')
    if area in AREA_KEYWORDS and area != 'rochdale':
        return area
    return postcode_area(address) or 'rochdale'

FOOD_HYGIENE_FIVE_STATE_FILE = ROOT / 'reports' / 'food_hygiene_5star_state.json'


def _five_star_candidates(records: list[dict[str, Any]], now: datetime) -> list[Candidate]:
    """New 5-out-of-5 ratings as good-news stories, a few per run."""
    import food_hygiene as _fh
    per_run = max(0, int(os.getenv('FOOD_HYGIENE_FIVE_STAR_PER_RUN', '3')))
    try:
        state = json.loads(FOOD_HYGIENE_FIVE_STATE_FILE.read_text(encoding='utf-8'))
    except FileNotFoundError:
        state = food_hygiene_empty_state()
    except Exception as exc:
        FOOD_HYGIENE_REPORT['five_star'] = {'status': f'state unreadable: {exc}'[:300]}
        return []
    offer, report = plan_single_ratings(records, state, _food_hygiene_published_urls(), now)
    offer.sort(key=lambda r: -r['rating_date'].timestamp())
    report['current_five_star'] = report.pop('current_low', len(records))
    report['offered_this_run'] = min(per_run, len(offer))
    FOOD_HYGIENE_REPORT['five_star'] = report
    try:
        FOOD_HYGIENE_FIVE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        FOOD_HYGIENE_FIVE_STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    except Exception as exc:
        log.warning('food hygiene 5-star state could not be saved: %s', exc)
    out: list[Candidate] = []
    for record in offer[:per_run]:
        story = _fh.five_star_story(record, checked_at=now)
        out.append(Candidate(
            source_name='Food Standards Agency',
            source_url=rating_source_url(record),
            source_title=story['title'],
            source_summary=story['excerpt'][:900],
            source_published_at=iso_utc(now),
            area=_food_hygiene_area(record['address']),
            category='business',
            source_body_excerpt=story['excerpt'][:900],
            source_kind='food_hygiene_rating',
            deterministic_draft=story,
        ))
    return out


def collect_food_hygiene_candidates() -> list[Candidate]:
    """FSA food hygiene: one story per NEW low rating, plus the monthly roundup.

    Primary data, not aggregation: the FSA publishes this API for reuse, so
    there is no robots.txt question and no other outlet to rewrite. Prose is
    generated deterministically in food_hygiene.py from published facts only
    and published verbatim.

    One fetch serves both outputs. New ratings are found by diffing the
    register against reports/food_hygiene_state.json, not by an
    inspection-date window: the FSA publishes a low rating weeks after the
    inspection, which is why the old eight-day window found nothing.
    """
    FOOD_HYGIENE_REPORT.clear()
    if os.getenv('FOOD_HYGIENE_ENABLED', 'true').lower() != 'true':
        FOOD_HYGIENE_REPORT['status'] = 'disabled'
        return []
    roundup_max = int(os.getenv('FOOD_HYGIENE_MAX_RATING', '1'))
    single_max = int(os.getenv('FOOD_HYGIENE_SINGLE_MAX_RATING', '1'))
    singles_on = os.getenv('FOOD_HYGIENE_SINGLE_ENABLED', 'true').lower() == 'true'
    try:
        five_on = os.getenv('FOOD_HYGIENE_FIVE_STAR_ENABLED', 'true').lower() == 'true'
        records = fetch_current_low_ratings(
            SESSION.get, max_rating=max(roundup_max, single_max),
            include_ratings=frozenset({5}) if five_on else frozenset())
    except Exception as exc:
        log.warning('FSA food hygiene API unavailable: %s', exc)
        FOOD_HYGIENE_REPORT['status'] = f'FSA API unavailable: {exc}'[:300]
        return []
    if not records:
        # fetch_current_low_ratings returns [] on a timeout rather than a
        # partial list, so this is "no data this run", never "no low ratings".
        FOOD_HYGIENE_REPORT['status'] = 'no data this run'
        return []

    now = datetime.now(timezone.utc)
    candidates: list[Candidate] = []
    five_star_records = [r for r in records if r['rating'] == 5]
    records = [r for r in records if r['rating'] <= max(roundup_max, single_max)]
    roundup_records = [r for r in records if r['rating'] <= roundup_max]
    borough_low_count = sum(1 for r in records if r['rating'] <= 1)

    if singles_on:
        try:
            state = json.loads(FOOD_HYGIENE_STATE_FILE.read_text(encoding='utf-8'))
        except FileNotFoundError:
            state = food_hygiene_empty_state()
        except Exception as exc:
            # A corrupt state file must not re-baseline silently (that would
            # bury every pending rating) nor re-offer the whole register.
            log.warning('food hygiene state unreadable, single-rating stories skipped this run: %s', exc)
            FOOD_HYGIENE_REPORT['single_ratings'] = {'status': f'state unreadable: {exc}'[:300]}
            state = None
        if state is not None:
            single_records = [r for r in records if r['rating'] <= single_max]
            offer, report = plan_single_ratings(single_records, state, _food_hygiene_published_urls(), now)
            FOOD_HYGIENE_REPORT['single_ratings'] = report
            try:
                FOOD_HYGIENE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                FOOD_HYGIENE_STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            except Exception as exc:
                log.warning('food hygiene state could not be saved: %s', exc)
            for record in offer:
                story = single_rating_story(record, borough_low_count=borough_low_count, checked_at=now)
                candidates.append(Candidate(
                    source_name='Food Standards Agency',
                    source_url=rating_source_url(record),
                    source_title=story['title'],
                    source_summary=story['excerpt'][:900],
                    # Detection time, not the inspection date: the rating was
                    # only published recently, and the inspection date is always
                    # weeks old, which the age gate would reject.
                    source_published_at=iso_utc(now),
                    area=_food_hygiene_area(record['address']),
                    category='health',
                    source_body_excerpt=story['excerpt'][:900],
                    source_kind='food_hygiene_rating',
                    deterministic_draft=story,
                ))

    if five_star_records:
        candidates.extend(_five_star_candidates(five_star_records, now))

    if roundup_records:
        detailed = roundup_paragraphs(roundup_records, now=now)
        # A stable per-month identity, so the roundup is published once a month
        # rather than re-offered on every run and deduplicated by chance.
        period = now.strftime('%Y-%m')
        candidates.append(Candidate(
            source_name='Food Standards Agency',
            source_url=f'https://ratings.food.gov.uk/open-data#rochdale-{period}',
            source_title=detailed['title'][:160],
            source_summary=detailed['summary'][:900],
            source_published_at=iso_utc(now),
            area='rochdale',
            category='health',
            source_body_excerpt=detailed['summary'][:900],
            source_kind='food_hygiene_roundup',
            deterministic_draft={
                'title': detailed['title'],
                'excerpt': detailed['summary'],
                'paragraphs': detailed['paragraphs'],
            },
        ))
    FOOD_HYGIENE_REPORT.setdefault('status', 'ok')
    return candidates

def candidate_related_record(candidate: Candidate) -> dict[str, str]:
    return {
        'name': candidate.source_name,
        'url': candidate.source_url,
        'title': candidate.source_title,
        'summary': candidate.source_summary[:1200],
        'published_at': candidate.source_published_at,
        'source_kind': candidate.source_kind,
        'discovery_query_label': candidate.discovery_query_label,
        'searched_location_slug': candidate.searched_location_slug,
        'searched_location_name': candidate.searched_location_name,
    }

def _candidate_primary_rank(item: Candidate) -> tuple[int, int, float, str]:
    """Rank a candidate for the primary (imaged, canonical) slot of a cluster.

    Google News / social wrapper URLs are discovery signals only: their page
    exposes Google/social chrome as og:image, and the wrapper can't be resolved
    to the publisher without Google's fragile decoder. So any real-publisher
    candidate outranks a wrapper for the primary slot, and among real
    publishers one that actually carries a usable image is preferred. A wrapper
    only becomes primary when every candidate in the cluster is a wrapper, in
    which case the story falls back to a clean branded placeholder rather than
    Google's logo. The wrapper's link is still retained as a related source, so
    readers can reach the Google-hosted copy.
    """
    is_real_publisher = 0 if is_disallowed_image_source(item.source_url) else 1
    has_usable_image = 1 if _source_image_allowed(item) else 0
    return (
        is_real_publisher,
        has_usable_image,
        authority_score(item),
        item.source_published_at,
    )


def deduplicate_and_cross_reference(candidates: Iterable[Candidate]) -> list[Candidate]:
    ordered = sorted(candidates, key=_candidate_primary_rank, reverse=True)
    primaries: list[Candidate] = []
    seen_urls: set[str] = set()
    story_blocklist = load_story_blocklist()
    for candidate in ordered:
        if source_is_denied(candidate.source_name, candidate.source_url):
            continue
        if is_own_publication(candidate):
            continue
        if is_blocked_text(candidate.source_title, candidate.source_url, story_blocklist):
            continue
        if not candidate.area:
            continue
        candidate.related_sources = [
            item for item in candidate.related_sources
            if not source_is_denied(item.get('name', ''), item.get('url', ''))
            and domain_of(str(item.get('url') or '')) != OWN_PUBLICATION_DOMAIN
        ]
        url_key = canonicalise_url(candidate.source_url)
        if url_key in seen_urls:
            continue
        seen_urls.add(url_key)
        matched = None
        for primary in primaries:
            if same_story(candidate, primary):
                matched = primary
                break
        if matched is None:
            candidate.story_key = build_story_key(candidate)
            primaries.append(candidate)
            continue
        matched.related_sources.append(candidate_related_record(candidate))
        matched.story_key = build_story_key(matched)
    return primaries

def load_json_list(path: Path) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []

def recent_existing_articles() -> list[dict[str, Any]]:
    """Retain the complete published archive; freshness only controls discovery.

    Earlier versions quietly discarded existing stories once they passed
    MAX_NEWS_AGE_HOURS, even though the front-page builder correctly keeps
    old news off Latest. This caused published records to disappear from
    articles.json, while the rewrite ledger still labelled them published.
    Explicit takedowns, locality, advertisement and quality checks still apply.
    """
    kept = []
    story_blocklist = load_story_blocklist()
    for article in load_json_list(OUTPUT_FILE):
        if (is_job_or_career_post(article) or is_classified_listing_post(article)):
            continue
        if is_blocked_article(article, story_blocklist):
            log.warning('Dropped editorially removed story from retained feed: %s', article.get('title'))
            continue
        source_name = str(article.get('source_name') or '')
        source_url = str(article.get('source_url') or '')
        if source_is_denied(source_name, source_url):
            continue
        if not article.get('editorial_lock'):
            # The editorial gate only vets NEW rewrites, so an advert or
            # listing that slipped in before the gate existed would
            # otherwise persist for its full retention window (a house-
            # rental listing and a property-auction listing both did).
            # Apply the same cheap template-language check to retained
            # headlines and standfirsts on every run. Hand-locked articles
            # are exempt: the editor has explicitly approved those.
            probe = _plain_text(f"{article.get('title') or ''} {article.get('excerpt') or ''}")
            if should_drop(probe, source_url):
                log.warning('Purged advert/listing-style article from retained feed: %s', article.get('title'))
                continue
            # Self-heal misplaced editorial furniture in retained copy: the
            # Crimestoppers service sentence belongs only in crime reports,
            # and the sympathy line only in reports of a death. The model
            # was adding both to everything, which also poisoned category
            # scoring ("police" filed community stories as crime).
            body = str(article.get('content_html') or '')
            if body:
                cleaned = body
                if str(article.get('category') or '') != 'crime':
                    cleaned = SERVICE_SENTENCE_RE.sub(' ', cleaned)
                plain_body = _plain_text(SYMPATHY_SENTENCE_RE.sub(' ', cleaned))
                if not re.search('\\b(?:died|dies|death|dead|killed|fatal(?:ly)?|inquest|funeral|passed away)\\b', plain_body, flags=re.IGNORECASE):
                    cleaned = SYMPATHY_SENTENCE_RE.sub(' ', cleaned)
                if cleaned != body:
                    cleaned = re.sub('\\s+', ' ', cleaned)
                    cleaned = re.sub('<p>\\s*</p>', '', cleaned)
                    article['content_html'] = cleaned.strip()
                    article['excerpt'] = normalise_ws(SYMPATHY_SENTENCE_RE.sub(' ', SERVICE_SENTENCE_RE.sub(' ', str(article.get('excerpt') or ''))))
        if article_is_low_quality(article):
            log.warning('Removed low-quality template article so it can be rewritten: %s', article.get('title'))
            continue
        published = parse_datetime(article.get('published_at'))
        source_kind = str(article.get('source_kind') or 'article')
        event_start = parse_datetime(article.get('event_start_at'))
        # Keep historic articles in the permanent feed. Front-page freshness
        # and event-date rules are enforced when derived views are generated,
        # not by deleting the source article record.
        if article_passes_locality(article):
            article['title'] = strip_markdown(article.get('title'))
            article['excerpt'] = strip_markdown(article.get('excerpt'))
            # Self-heal categories on retained articles: score-based
            # recategorisation from the article's own final text, so old
            # stock misfiled by first-match category selection (a football
            # report labelled traffic because one paragraph mentioned
            # matchday congestion) is corrected on the next run. When the
            # card image is a category stock image, it moves with the
            # category; genuine source images are never touched.
            # Ticket events are exempt: their category is "events" by
            # definition, and text scoring misfiles them (a concert whose
            # only category keyword was "opening" scored as business).
            if source_kind == 'event':
                if article.get('category') != 'events' and not article.get('editorial_lock'):
                    article['category'] = 'events'
                    article['types'] = ['events']
                kept.append(article)
                continue
            text = ' '.join(str(article.get(field) or '') for field in ('title', 'excerpt', 'content_html'))
            corrected = editorial_category(text, fallback=str(article.get('category') or 'news'))
            if corrected != article.get('category') and not article.get('editorial_lock'):
                article['category'] = corrected
                # police_matter follows the category both ways: it adds the
                # "report it to police" box and the comments rule keys on it.
                article['police_matter'] = corrected == 'crime'
            kept.append(article)
    return dedupe_article_records(kept)

def _source_image_allowed(candidate: Candidate) -> bool:
    """Publisher metadata is not a licence; only explicit image permissions qualify.

    Most source photos are evaluated by repair_generated_article_images.py
    using the original page's ImageObject licence after scraping. Do not
    cache an unlicensed press photograph just because it appears as og:image.
    """
    if not USE_SOURCE_IMAGES:
        return False
    image_url = str(candidate.image_candidate_url or "").strip()
    if not image_url or is_disallowed_image_host(image_url):
        return False
    from licensed_source_images import canonical, permission_entries
    return canonical(image_url) in permission_entries()




def cache_source_image(
    candidate: Candidate,
    category: str,
) -> tuple[str, str, str, str]:
    """Cache the publisher image and return attribution metadata.

    Returns:
        image_url, image_credit, image_credit_url, original_image_url
    """
    # No image. ensure_article_images composes the story card later; returning a
    # flat category placeholder here produced a second, inconsistent card style.
    fallback = ""

    if is_subtle_source(candidate.source_name, candidate.source_url):
        return fallback, "Rochdale Daily category image", "", ""

    if not _source_image_allowed(candidate):
        return fallback, "Rochdale Daily category image", "", ""

    original_image_url = str(candidate.image_candidate_url).strip()
    target_name = f"{stable_id(candidate.source_url)}.jpg"
    relative_path = f"assets/img/generated/{target_name}"
    target_path = GENERATED_IMAGE_DIR / target_name

    from licensed_source_images import canonical, permission_entries
    evidence = permission_entries().get(canonical(original_image_url), {})
    credit = str(evidence.get("creator") or normalise_ws(candidate.source_name) or domain_of(candidate.source_url))
    license_name = str(evidence.get("license_name") or "Used with permission")
    credit = f"{credit} / {license_name}"
    credit_url = str(evidence.get("evidence_url") or candidate.source_url)

    if target_path.exists() and target_path.stat().st_size > 5000:
        return relative_path, credit, credit_url, original_image_url

    try:
        response = SESSION.get(
            original_image_url,
            timeout=REQUEST_TIMEOUT,
            stream=True,
            headers={
                "Referer": candidate.source_url,
                "User-Agent": SESSION.headers.get(
                    "User-Agent",
                    "RochdaleDaily/3.2",
                ),
            },
        )
        response.raise_for_status()

        content_type = str(response.headers.get("content-type") or "").lower()
        if content_type and not content_type.startswith("image/"):
            raise ValueError(f"unexpected content type: {content_type}")

        content = response.content
        if not content:
            raise ValueError("empty image response")
        if len(content) > 10_000_000:
            raise ValueError("image exceeded 10 MB")

        image = Image.open(io.BytesIO(content))
        image = ImageOps.exif_transpose(image).convert("RGB")

        if image.width < 240 or image.height < 135:
            raise ValueError(
                f"source image too small: {image.width}x{image.height}"
            )

        image = ImageOps.fit(
            image,
            (1200, 675),
            method=Image.Resampling.LANCZOS,
        )
        image.save(
            target_path,
            format="JPEG",
            quality=86,
            optimize=True,
        )

        return relative_path, credit, credit_url, original_image_url
    except (
        requests.RequestException,
        OSError,
        ValueError,
        UnidentifiedImageError,
    ) as exc:
        log.info(
            "Could not cache source image for %s (%s): %s",
            candidate.source_url,
            original_image_url,
            exc,
        )
        return (
            fallback,
            "Rochdale Daily category image",
            "",
            original_image_url,
        )


def source_image(
    candidate: Candidate,
    category: str,
    title: str = "",
) -> tuple[str, str, str, str]:
    from story_image import (  # local import: avoids a module-level cycle
        CARDS_DIR,
        _folder_credit,
        find_library_photo,
    )

    cat_key = str(category or "").casefold()

    def library_match() -> tuple[str, str, str, str] | None:
        """A curated photo the editor placed for this specific story, or None.

        Named after the article slug (or a headline term) in assets/img/cards/.
        image_credit_url stays empty: a curated library photo is our own
        illustration, not a reused publisher image, so it must not be tagged
        publisher-image-cached-and-credited downstream.
        """
        match = find_library_photo(
            title, make_slug(title), cat_key, CARDS_DIR,
            slug_only=False,
        )
        if match is None:
            return None
        library_path = str(match.as_posix())
        library_credit = (
            _folder_credit(re.sub(r"-\d+$", "", match.stem), CARDS_DIR)
            or _folder_credit(match.stem, CARDS_DIR)
            or "Rochdale Daily"
        )
        return library_path, library_credit, "", ""

    # Crime is handled deliberately and separately. A crime story may carry a
    # curated photo the editor has placed in assets/img/cards/ - matched by
    # exact slug OR by a headline keyword (e.g. andy_burnham.jpg on a story
    # naming him, or grooming_gang.jpg on a story with that phrase). The editor
    # is responsible for only using topic/keyword crime cards where the image is
    # safe on ANY story about that topic; a photo of identifiable individuals
    # should be placed by exact slug so it cannot attach to an unrelated case.
    # What stays blocked unconditionally: a crime story is NEVER given an
    # automatically SCRAPED publisher image (a copyrighted press photo, or a
    # photo of a named individual pulled without review). Crime therefore skips
    # cache_source_image entirely and falls back to the category stock card when
    # no curated photo matches.
    if cat_key == "crime":
        curated = library_match()
        if curated is not None:
            return curated
        return "", "Rochdale Daily", "", ""

    image_url, image_credit, image_credit_url, original_image_url = (
        cache_source_image(candidate, category)
    )

    # A real, credited publisher image was cached: keep it, it is the actual
    # subject of the story and beats a library photo.
    if image_credit_url:
        return image_url, image_credit, image_credit_url, original_image_url

    # Otherwise cache_source_image returned a category stock fallback. Before
    # accepting it, check whether the headline names something we hold a curated
    # photo for. If so, that photo is a better, deliberate illustration than
    # generic stock art. This is not an extra fallback tier: it only replaces
    # the stock image with a photo the editor placed and named, and only when
    # the headline actually matches. A headline that names nothing in the
    # library keeps the stock fallback exactly as before.
    curated = library_match()
    if curated is not None:
        library_path, library_credit, _, _ = curated
        return library_path, library_credit, "", original_image_url
    return image_url, image_credit, image_credit_url, original_image_url


POSTCODE_RE = re.compile('\\b[A-Z]{1,2}\\d[A-Z\\d]?\\s*\\d[A-Z]{2}\\b', re.IGNORECASE)
ADDRESS_RE = re.compile("\\b\\d{1,4}[A-Za-z]?\\s+(?:[A-Z][a-z'-]+\\s+){0,4}(?:Street|St|Road|Rd|Lane|Ln|Drive|Dr|Avenue|Ave|Close|Court|Way|Crescent|Place|Terrace|Gardens|Grove)\\b", re.IGNORECASE)
PERSON_RE = re.compile("\\b(?:Mr|Mrs|Ms|Miss|Dr)?\\s*([A-Z][a-z'-]+(?:\\s+[A-Z][a-z'-]+){1,2})\\b")
NAME_EXCLUSIONS = {'Greater Manchester', 'Rochdale Daily', 'Rochdale Council', 'Rochdale Borough Council', 'Greater Manchester Police', 'Manchester Evening News', 'Rochdale AFC', 'Rochdale Hornets', 'National Highways', 'Bee Network', 'Northern Care Alliance', 'Pennine Care', 'Hopwood Hall', 'United Kingdom'}

def source_person_names(text: str) -> set[str]:
    found = set()
    for match in PERSON_RE.finditer(text):
        name = normalise_ws(match.group(1))
        if name not in NAME_EXCLUSIONS and (not any((place.lower() in name.lower() for place in LOCAL_TERMS))):
            found.add(name)
    return found

def anonymise_output(text: str, source_text: str) -> str:
    result = POSTCODE_RE.sub('the Rochdale area', str(text or ''))
    result = ADDRESS_RE.sub('a location in the Rochdale borough', result)
    for name in sorted(source_person_names(source_text), key=len, reverse=True):
        result = re.sub(f'\\b{re.escape(name)}\\b', 'an individual', result, flags=re.IGNORECASE)
    result = re.sub("\\b(?:Mr|Mrs|Ms|Miss)\\s+[A-Z][a-z'-]+\\b", 'the individual', result)
    return strip_markdown(result)

def default_legal_disclaimer(sensitive: bool) -> str:
    if sensitive:
        return 'This report is based on information published by identified public sources. No finding of guilt should be inferred from an arrest, allegation or charge. Anyone accused of an offence is presumed innocent unless and until convicted, and the article may be updated as verified information changes.'
    return 'This article was compiled from identified public sources and may be updated when further verified information becomes available.'


GENERIC_ARTICLE_PATTERNS = (
    r"\bhas published (?:a|an) (?:crime|police|court|public[- ]safety|news) update\b",
    r"\bthe (?:source|source item|original source) is (?:linked|included|titled)\b",
    r"\bthe update was published by\b",
    r"\bhas been categorised as\b",
    r"\bfurther confirmed information will be added\b",
    r"\bwill update this report if the identified source\b",
    r"\bthe article remains open to correction\b",
    r"\bthis automated brief does not add\b",
    r"\breaders can use the source link\b",
)
GENERIC_ARTICLE_RE = re.compile("|".join(GENERIC_ARTICLE_PATTERNS), re.IGNORECASE)
QUALITY_STOPWORDS = {
    'about', 'after', 'again', 'against', 'also', 'among', 'because', 'before',
    'being', 'between', 'could', 'from', 'have', 'into', 'latest', 'local',
    'more', 'news', 'over', 'said', 'says', 'that', 'their', 'there', 'these',
    'they', 'this', 'through', 'today', 'under', 'update', 'updates', 'what',
    'when', 'where', 'which', 'with', 'would', 'will', 'rochdale', 'greater',
    'manchester', 'source', 'report', 'reports', 'reported',
}


def redact_private_location(value: Any) -> str:
    """Remove private addresses without turning every adult name into 'an individual'."""
    text = POSTCODE_RE.sub('the Rochdale area', str(value or ''))
    text = ADDRESS_RE.sub('a location in the Rochdale borough', text)
    return strip_markdown(text)


def compact_source_value(value: Any, limit: int = 2600) -> str:
    text = _plain_text(value)
    if len(text) <= limit:
        return text
    shortened = text[:limit]
    boundary = max(shortened.rfind('. '), shortened.rfind('! '), shortened.rfind('? '))
    if boundary >= int(limit * 0.62):
        shortened = shortened[: boundary + 1]
    return shortened.strip()


def article_is_low_quality(article: dict[str, Any]) -> bool:
    route = str(article.get('publication_route') or '').lower()
    if route in {'direct-crime-autopublish', 'automatic-attributed-crime-fallback', 'source-led-fallback'}:
        return True
    text = _plain_text(' '.join(str(article.get(field) or '') for field in ('title', 'excerpt', 'summary', 'content_html')))
    return bool(GENERIC_ARTICLE_RE.search(text))

def rewrite_candidate(candidate: Candidate, client: OpenAI | None) -> dict[str, Any] | None:
    if is_non_article_service_page(candidate.source_url):
        note_rewrite_skip('non-article service dashboard')
        return None
    # Check the primary source before the model can omit a foreign place.
    # Newsletter and immediate-watch candidates can bypass normal selection.
    source_location = " ".join(str(getattr(candidate, key, "") or "") for key in (
        "source_title", "source_summary", "source_body_excerpt", "event_location", "newsletter_headline",
    ))
    if overseas_namesake(locality_text(source_location)):
        note_rewrite_skip("overseas namesake outside Rochdale borough")
        return None
    clean_candidate_public_text(candidate)
    if (is_job_or_career_post(candidate) or is_classified_listing_post(candidate)):
        log.info('Rejected careers/vacancy post: %s', candidate.source_url)
        note_rewrite_skip('careers or vacancy post')
        return None

    source_records = [{
        'name': candidate.source_name,
        'url': candidate.source_url,
        'title': candidate.source_title,
        'summary': candidate.source_summary,
        'body_excerpt': candidate.source_body_excerpt,
        'published_at': candidate.source_published_at,
        'source_kind': candidate.source_kind,
        'event_start_at': candidate.event_start_at,
        'event_end_at': candidate.event_end_at,
        'event_location': candidate.event_location,
        'discovery_query_label': candidate.discovery_query_label,
        'searched_location_slug': candidate.searched_location_slug,
        'searched_location_name': candidate.searched_location_name,
    }] + candidate.related_sources[:11]
    source_records = enrich_source_records(source_records)
    context_research_status = []
    if client is not None and os.getenv('OPENAI_API_KEY') and not candidate.deterministic_draft:
        from context_research import gather as gather_context
        source_records, context_research_status = gather_context(
            candidate, source_records, page_metadata, source_is_denied, ROOT)
    source_records = compact_source_records(source_records)
    social_context = candidate.social_context[:SOCIAL_MAX_OFFICIAL_UPDATES + SOCIAL_MAX_PUBLIC_REACTIONS]
    source_text = normalise_ws(' '.join(
        f"[SOURCE ROLE: {item.get('context_role', 'same_incident')}; source date: {item.get('published_at', 'unknown')}; URL: {item.get('url', '')}] {item.get('title', '')} {item.get('summary', '')} {item.get('body_excerpt', '')}"
        for item in source_records
    ))[:32000]

    sensitive = is_sensitive(source_text, candidate.category)

    # Trusted structured-data source: the draft was generated deterministically
    # from published facts (the FSA roundup) and must be published verbatim, not
    # rewritten. Sending a list of 60+ named businesses tied to hygiene scores
    # through the model risks a name, address or rating being altered - a
    # defamation exposure - and needlessly drops entries. So it bypasses the
    # rewrite entirely, keeps every business, and skips the 8-paragraph cap that
    # exists to keep rewritten articles tight.
    deterministic = candidate.deterministic_draft
    if deterministic:
        draft = deterministic
        title = strip_markdown(draft.get('title'))[:160]
        excerpt = clip(strip_markdown(draft.get('excerpt')))
        paragraphs = [strip_markdown(item) for item in draft.get('paragraphs', []) if strip_markdown(item)]
    else:
        if client is None:
            log.error('OpenAI is unavailable; refusing to publish generic filler for %s', candidate.source_url)
            note_rewrite_skip('OpenAI unavailable')
            return None

        draft = request_grounded_draft(
            candidate,
            client,
            source_records,
            social_context,
            source_text,
            sensitive,
        )
        if draft is None:
            # The terminal reason (OpenAI failure / editorial gate / quality gate)
            # has already been recorded by request_article via on_skip.
            log.warning('No coherent grounded rewrite could be produced; skipped: %s', candidate.source_url)
            return None

        title = strip_markdown(draft.get('title'))[:160]
        excerpt = clip(strip_markdown(draft.get('excerpt')))
        paragraphs = [strip_markdown(item) for item in draft.get('paragraphs', []) if strip_markdown(item)][:8]
    community_reaction = strip_markdown(draft.get('community_reaction', ''))[:500]
    social_context_used = bool(draft.get('social_context_used'))
    draft_category = str(draft.get('category') or '')
    # Categorise the PUBLISHED article only. Raw source_text is excluded:
    # a story found via a traffic search query can arrive wrapped in traffic
    # page furniture, and those words outvoted the finished football
    # report's own vocabulary (live example: "Rochdale to face Swindon Town"
    # labelled traffic).
    category_evidence = normalise_ws(
        f"{title} {excerpt} {' '.join(paragraphs)}"
    )
    category = editorial_category(
        category_evidence,
        draft_category or candidate.category or 'news',
    )
    if deterministic and candidate.category in PUBLISHED_CATEGORIES:
        # The collector knows what its own structured data is. Scoring the
        # roundup's vocabulary ("food businesses") filed it under business.
        category = candidate.category
    area = str(draft.get('area') or candidate.area)
    if category not in PUBLISHED_CATEGORIES:
        category = 'news'
    if area not in AREA_KEYWORDS:
        area = candidate.area if candidate.area in AREA_KEYWORDS else 'rochdale'

    # The category is now final, so misplaced furniture can be removed
    # deterministically: the Crimestoppers service sentence outside crime
    # reports, and the sympathy line outside reports of a death. The house
    # style forbids both, but the model was adding them anyway, and the
    # word "police" inside the service sentence then dragged whole
    # community stories into the crime category.
    paragraphs = strip_service_furniture(paragraphs, category)

    public_reaction_count = sum(1 for item in candidate.social_context if item.get('kind') == 'public_reaction')
    official_social_count = sum(1 for item in candidate.social_context if item.get('kind') == 'official_update')
    if sensitive:
        # The model is instructed not to identify protected people. The deterministic
        # layer only removes private locations; it no longer destroys legitimate adult
        # defendant/offender names by replacing every person with "an individual".
        title = redact_private_location(title)
        excerpt = redact_private_location(excerpt)
        paragraphs = [redact_private_location(paragraph) for paragraph in paragraphs]
        paragraphs = [paragraph for paragraph in paragraphs if paragraph]
        community_reaction = ''
        social_context_used = False
    if public_reaction_count < SOCIAL_MIN_PUBLIC_REACTIONS:
        community_reaction = ''
        if official_social_count == 0:
            social_context_used = False
    if community_reaction:
        community_reaction = redact_private_location(community_reaction)
        paragraphs.append(f'Community reaction: {community_reaction}')

    # Phone-length paragraphs (reader_copy.py): re-broken at sentence
    # boundaries after every other paragraph pass, so the 8-paragraph cap above
    # has already been applied to the model's paragraphs and no words are lost.
    if not deterministic:
        paragraphs = tidy_paragraphs(paragraphs)
    social_headline = '' if sensitive else clean_social_headline(draft.get('social_headline'), title)

    final_draft = {
        'publishable': True,
        'title': title,
        'excerpt': excerpt,
        'paragraphs': paragraphs,
    }
    # The quality gate checks a MODEL's rewrite against its sources: years the
    # sources never mention, passages copied word for word, facts dropped. A
    # deterministic draft was never rewritten. Its prose is the published FSA
    # record, so every one of those checks misfires on it: the inspection dates
    # are "unsupported years" because the candidate carries only a 900-character
    # summary as source text, and the summary itself is a "verbatim passage".
    # Measured 9 October 2026: the October roundup (65 businesses) was rejected
    # three times for "unsupported calendar year(s) 2025" and then held for the
    # month. Its correctness is guarded where it is generated, in
    # food_hygiene.py and test_food_hygiene.py, not here.
    final_issues = [] if deterministic else draft_quality_issues(final_draft, source_text, candidate)
    if final_issues:
        # Integrity failures still spike the story. House-style failures no
        # longer do: this second gate was binning drafts the repair loop had
        # already decided were worth running, so a story could survive four
        # repair attempts and still die one step later over a colon in the
        # headline. Both gates now apply the same rule.
        blocking = editorial_integrity_issues(final_issues)
        if blocking:
            log.warning('Final rewrite failed quality checks for %s: %s', candidate.source_url, '; '.join(blocking))
            # Record WHICH check failed, not merely that one did. This is the
            # largest single loss in the pipeline and the reason it stayed
            # invisible: the counter said 22 skipped and nothing said why.
            note_rewrite_skip(f'quality check: {blocking[0]}')
            return None
        log.warning(
            'Publishing %s with house-style issues outstanding: %s',
            candidate.source_url, '; '.join(final_issues),
        )
        note_style_issue(final_issues[0])

    if (
        candidate.source_kind != 'live'
        and not str(candidate.image_candidate_url or '').strip()
        and not is_disallowed_image_source(candidate.source_url)
    ):
        # Google News and rss_only sources deliberately skip the
        # metadata/image fetch during discovery (collect_rss_candidates)
        # to avoid re-triggering Google's request-volume rate limiting —
        # but that means the vast majority of candidates never even
        # attempt to find a publisher image, and fall back to generic
        # category stock art. This backfill runs only for the handful of
        # candidates actually selected for rewrite each run (tens, not
        # the hundreds of raw candidates collected), so it carries none
        # of that rate-limit risk.
        #
        # It must NOT run on an unresolved news.google.com wrapper: that
        # page's og:image is the Google News logo, which would then be
        # cached and mis-credited to the real publisher named in the RSS
        # feed. Such candidates fall back to clean category artwork until
        # resolve_google_news_sources.py recovers the true publisher URL.
        try:
            backfill_meta = page_metadata(candidate.source_url)
            if backfill_meta.get('image'):
                candidate.image_candidate_url = backfill_meta['image']
        except Exception as exc:
            log.debug('Image backfill failed for %s: %s', candidate.source_url, exc)

    image_url, image_credit, image_credit_url, original_image_url = source_image(candidate, category, title)
    source_urls = [item['url'] for item in source_records if item.get('url')]
    source_names = [str(item.get('name') or '') for item in source_records if item.get('url')]
    legal_disclaimer = strip_markdown(draft.get('legal_disclaimer')) or default_legal_disclaimer(sensitive)
    right_to_reply = strip_markdown(draft.get('right_to_reply')) or f'Anyone directly affected may request a correction or right of reply by emailing {RIGHT_TO_REPLY_EMAIL}.'
    if sensitive:
        legal_disclaimer = redact_private_location(legal_disclaimer)
        right_to_reply = redact_private_location(right_to_reply)
    impact = None if deterministic else local_impact.build(
        draft.get('local_impact'),
        title=title, excerpt=excerpt, paragraphs=paragraphs,
        category=category, area=area, sensitive=bool(sensitive),
        police_matter=category == 'crime',
    )

    return {
        'id': stable_id(candidate.source_url),
        'story_key': candidate.story_key or build_story_key(candidate),
        'title': title,
        'slug': make_slug(title),
        'excerpt': excerpt,
        # Petitions, fundraisers and official resources close the story when
        # the sources give their address (editorial_upgrade.verified_useful_links).
        # 'What it means for <place>' box (local_impact.py): restates the
        # article's own facts for non-crime stories; omitted when it cannot.
        'content_html': local_impact.paragraphs_with_box(
                            [f'<p>{html.escape(paragraph)}</p>' for paragraph in paragraphs],
                            local_impact.render(impact, make_slug(title)))
                        + useful_links_html(verified_useful_links(draft.get('useful_links'), source_text)),
        'social_headline': social_headline,
        'area': area,
        'category': category,
        'types': [category],
        'published_at': candidate.source_published_at,
        'scraped_at': iso_utc(utc_now()),
        'image_url': image_url,
        'image_credit': image_credit,
        'image_credit_url': image_credit_url,
        'source_image_candidate_url': original_image_url,
        'source_image_reuse_status': (
            'publisher-image-cached-and-credited'
            if image_credit_url
            else 'curated-library-photo'
            if image_url.startswith('assets/img/cards/')
            else 'category-fallback'
        ),
        'event_start_at': candidate.event_start_at,
        'event_end_at': candidate.event_end_at,
        'event_location': candidate.event_location,
        'source_kind': candidate.source_kind,
        'source_name': candidate.source_name,
        'source_url': candidate.source_url,
        'source_names': source_names,
        'source_urls': source_urls,
        'source_count': len(source_urls),
        'locality_evidence': source_locality_evidence(candidate),
        'context_research': context_research_status,
        'social_context_used': social_context_used,
        'social_reaction_count': public_reaction_count,
        'official_social_update_count': official_social_count,
        'social_platforms': sorted({str(item.get('platform')) for item in candidate.social_context if item.get('platform')}),
        'social_context_note': 'Public reactions are anonymised, aggregated and not treated as evidence. Raw comments are not stored in the public article feed.' if social_context_used else '',
        'sensitive_story': sensitive,
        'police_matter': category == 'crime',
        'requires_approval': False,
        'legal_disclaimer': legal_disclaimer,
        'right_to_reply': right_to_reply,
        'byline': 'Rochdale Daily Newsdesk',
        'status': 'published',
        'publication_route': 'ai-grounded-rewrite',
        'rewrite_quality_checked': True,
        'editorial_style_version': STYLE_VERSION,
        'style_rewrite_status': 'generated-in-house-style',
        'discovery_query_label': candidate.discovery_query_label,
        'searched_location_slug': candidate.searched_location_slug,
        'searched_location_name': candidate.searched_location_name,
        **({'must_cover_source': candidate.must_cover_source, 'newsletter_headline': candidate.newsletter_headline}
           if candidate.must_cover_source else {}),
    }

def write_json_atomic(path: Path, payload: Any) -> None:
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)

def safe_collect(name: str, collector: Any, collector_counts: dict[str, int], collector_errors: dict[str, str]) -> list[Candidate]:
    try:
        items = collector()
        collector_counts[name] = len(items)
        return items
    except Exception as exc:
        log.exception('Collector failed: %s', name)
        collector_counts[name] = 0
        collector_errors[name] = str(exc)
        return []


# ROCHDALE_EDITORIAL_QUALITY_V2
def categorise(text: str) -> str:
    return editorial_category(text, "news")


# Court and crime wording that settles the section on its own, even in a
# headline-only discovery snippet. Measured 29 Nov 2026: "Killer who hid wife's
# body under bed is jailed for life" (Rochdale Times) scored one crime point,
# under the two the classifier needs, so it fell back to the category of the
# search that found it -- the roads search -- and was filed as traffic. "Man
# admits murder of Keeley 'Kiki' Aspinall" went the same way.
COURT_OR_CRIME_RE = re.compile(
    r"\b(?:jailed|sentenced|convicted|charged with|charged after|pleads? (?:not )?guilty|"
    r"admits? (?:murder|manslaughter|killing|assault|robbery|burglary|theft|fraud)|"
    r"denies (?:murder|manslaughter|charges?)|murder(?:ed|s)?|manslaughter|killer|"
    r"crown court|magistrates'? court|in court|on trial|trial (?:of|told|hears)|"
    r"arrested|arrests? (?:made|after|over|following)|stabb(?:ed|ing)|robbery|burglary|assault(?:ed)?|"
    r"rape|sexual assault|life sentence|minimum term|remanded in custody)\b",
    re.IGNORECASE,
)


def discovery_category(text: str, fallback: str) -> str:
    """Section for a newly discovered candidate.

    The text decides when it can. Only when it cannot does the category of the
    search or source that found the story apply -- and a search label never
    files a court or crime story under traffic, transport or anything else.
    """
    found = categorise(text)
    if found != 'news':
        return found
    clean = str(fallback or 'news').strip().lower() or 'news'
    if clean != 'crime' and COURT_OR_CRIME_RE.search(text or ''):
        return 'crime'
    return clean


def article_public_word_count(article: dict[str, Any]) -> int:
    return editorial_word_count(article)


# Heavy-namesake towns (middleton, wardle, norden, bamford, healey, hopwood)
# are deliberately ABSENT from this finished-text acceptance regex. "In
# Middleton" appears in finished copy about Middleton, Nova Scotia and
# Middleton, Wisconsin precisely because the namesake fooled the earlier
# stages; those names must earn locality through locality_evidence(), where
# the known-publisher rule and the impostor/rival vetoes apply. The names
# kept here have no significant namesakes.
BOROUGH_FINISHED_LOCATION_RE = re.compile(
    r"\b(?:in|at|near|around|across|from|within|throughout|towards|outside|serving|based in|located in)\s+"
    r"(?:the\s+)?(?:heywood|littleborough|milnrow|newhey|"
    r"kirkholt|castleton|spotland|falinge|deeplish|smallbridge|firgrove|shawclough|"
    r"balderstone|darnhill|alkrington|boarshaw|smithy bridge|rochdale)\b|"
    r"\b(?:heywood|littleborough|milnrow|newhey|kirkholt|"
    r"castleton|spotland|falinge|deeplish|smallbridge|firgrove|shawclough|balderstone|"
    r"darnhill|alkrington|boarshaw|smithy bridge)\s+"
    r"(?:town|town centre|area|ward|estate|village|residents|community|road|street|school|"
    r"college|library|station|market|business|businesses|shops|club|services|families)\b",
    re.IGNORECASE,
)


def source_locality_evidence(candidate: Any) -> list[str]:
    """Borough place names the candidate's own source text locates it in.

    Only names from BOROUGH_PLACE_NAMES are kept (never source wording), and
    only when the source text itself places the story there.
    """
    # Road and canal names ("Rochdale Road" in Manchester) and lists of
    # districts ("Bury, Bolton and Rochdale") are not where a story is.
    text = mask_non_place_mentions(normalise_ws(" ".join(
        str(getattr(candidate, name, "") or "")
        for name in ("source_title", "source_summary", "source_body_excerpt", "event_location")
    )))
    found: list[str] = []
    for place in BOROUGH_PLACE_NAMES:
        if re.search(rf"\b{re.escape(place)}\b", text, flags=re.IGNORECASE):
            found.append(place.title())
    return found[:6]


BOROUGH_PLACE_NAMES = (
    "rochdale", "heywood", "middleton", "littleborough", "milnrow", "newhey",
    "wardle", "norden", "bamford", "castleton", "kirkholt", "spotland",
    "falinge", "deeplish", "smallbridge", "firgrove", "shawclough",
    "balderstone", "darnhill", "alkrington", "boarshaw", "smithy bridge",
)


def article_passes_locality(article: dict[str, Any]) -> bool:
    """Final fail-closed locality validation for finished articles.

    Explicit foreign or rival geography always wins over a matching Rochdale
    neighbourhood name, assigned area, search query, or trusted-source flag.
    This prevents namesake stories such as Castleton, Hudson, New York from
    being published as Castleton, Rochdale.
    """
    source_name = normalise_ws(article.get("source_name", ""))
    source_url = str(article.get("source_url") or "")
    source_domain = domain_of(source_url)
    text = " ".join(
        str(article.get(field) or "")
        for field in (
            "title", "excerpt", "summary", "content_html",
            "event_location", "source_title", "source_summary",
            "source_body_excerpt",
        )
    )
    # Borough places the SOURCE named (recorded when the article was built).
    # A rewrite that says "Molesworth Street" and "the Oldham Road shop" but
    # never "Rochdale" was rejected as non-local on 17 Nov 2026 (Springhill
    # Hospice break-ins), although the source plainly said "Molesworth
    # Street, Rochdale". Only place names are kept, never source wording.
    copy_text = " ".join(
        str(article.get(field) or "")
        for field in ("title", "excerpt", "summary", "content_html", "event_location")
    )
    # Evidence stored before 19 Dec 2026 recorded "Rochdale" for Rochdale
    # Road in Manchester and for "Bury, Bolton and Rochdale". When the copy
    # itself only says Rochdale inside a road name or district list, the
    # stored "Rochdale" is that same mention and proves nothing.
    copy_plain = locality_text(copy_text)
    rochdale_only_non_place = bool(
        re.search(r"\brochdale\b", copy_plain, re.IGNORECASE)
        and not re.search(r"\brochdale\b", mask_non_place_mentions(copy_plain), re.IGNORECASE)
    )
    text += " " + " ".join(
        f"in {place}" for place in (article.get("locality_evidence") or [])
        if isinstance(place, str)
        and not (rochdale_only_non_place and place.strip().lower() == "rochdale")
    )
    text = mask_non_place_mentions(text, district_lists=False)

    if source_is_denied(source_name, source_url):
        return False

    # 19 Dec 2026: "stop turning things down unless they aren't Rochdale".
    # A headline that locates the story somewhere else (in Bolton, at the
    # Trafford Centre, in Ripponden) needs a borough angle in the copy
    # readers see: someone from the borough, a borough place. This applies
    # to newsletter must-cover stories too, which otherwise bypass the
    # evidence checks; Greater Manchester-wide stories are unaffected.
    if headline_places_story_elsewhere(str(article.get("title") or "")) and not copy_has_borough_angle(copy_text):
        return False

    # The editor rules every MEN MyRochdale newsletter story in (3 Nov 2026).
    # Without this the retention pass would delete a Greater Manchester-wide
    # newsletter story from the archive on the run after it was published.
    if article.get('must_cover_source'):
        return not overseas_namesake(locality_text(text))

    # This veto must be first. Positive local tokens must never cancel explicit
    # evidence of New York, another US state, another UK town, or other known
    # non-local geography.
    if has_disqualifying_evidence(text, source_name, source_url):
        return False

    if article_is_local(article):
        return True

    # The borough places the source named (stored above as "in <place>")
    # are scored by the same rules as any other text, so "in Middleton"
    # from the Rochdale Times counts while "in Middleton" from an unknown
    # publisher still needs more.
    if is_local(text, source_name, source_url):
        return True

    trusted_names = {
        str(source.get("name") or "")
        for source in DISCOVERY_PAGES + LIVE_PAGE_SOURCES
        if source.get("trusted_local")
    } | {
        str(page.get("name") or "")
        for page in PUBLIC_FACEBOOK_PAGES
        if page.get("trusted_local")
    }
    trusted_domains = {
        domain_of(str(source.get("url") or ""))
        for source in DISCOVERY_PAGES + LIVE_PAGE_SOURCES
        if source.get("trusted_local")
    }
    if source_name in trusted_names or source_domain in trusted_domains:
        return True

    return bool(
        rochdale_traffic_area(text)
        or BOROUGH_FINISHED_LOCATION_RE.search(normalise_ws(text))
    )


def enrich_source_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return editorial_enrich_records(
        records,
        page_metadata,
        canonicalise_url,
        source_is_denied,
        log,
    )


def compact_source_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return editorial_compact_records(records)


def draft_quality_issues(draft: Any, source_text: str, candidate: Candidate) -> list[str]:
    return editorial_quality_issues(draft, source_text, str(getattr(candidate, 'source_kind', '') or ''))


def request_grounded_draft(
    candidate: Candidate,
    client: OpenAI,
    source_records: list[dict[str, Any]],
    social_context: list[dict[str, Any]],
    source_text: str,
    sensitive: bool,
) -> dict[str, Any] | None:
    return editorial_request_article(
        client=client,
        model=OPENAI_MODEL,
        schema=ARTICLE_SCHEMA,
        candidate=candidate,
        source_records=source_records,
        social_context=social_context,
        source_text=source_text,
        sensitive=sensitive,
        right_to_reply_email=RIGHT_TO_REPLY_EMAIL,
        logger=log,
        on_skip=note_rewrite_skip,
    )


# ---------------------------------------------------------------------------
# Rewrite ledger: one rewrite per piece of source material.
#
# Measured 2-8 October 2026: 5,347 rewrite attempts across 692 runs covered only
# 175 distinct source links and produced 46 new stories. Two causes:
#
#   * dedupe_article_records() recomputes every stored article's story_key from
#     the REWRITTEN text on every run, so a candidate's key (computed from the
#     source headline) never matched the article it had already produced. Each
#     published story therefore looked brand new and was rewritten again on
#     every run for as long as its source stayed inside the publish window.
#   * a candidate the gates turned down left no trace, so it was sent back to
#     the model every run and turned down again ("not local" 2,337 times).
#
# The ledger records the outcome of every attempt against the candidate's own
# source URL - an identity no later step rewrites. A candidate is attempted
# again only when it brings a source URL the ledger has never seen, when its
# last attempt was a provider failure, or - for a rejection, because one model
# verdict is not proof - until it has been turned down
# REWRITE_REJECTION_ATTEMPT_LIMIT times running. Nothing is published through this
# code: it only ever REMOVES work, and every story it holds back is named with
# its reason in scraper_status.json so a wrongly held story is visible.
# ---------------------------------------------------------------------------
REWRITE_LEDGER_FILE = ROOT / 'rewrite_ledger.json'
REWRITE_LEDGER_RETENTION_HOURS = max(100, int(os.getenv('REWRITE_LEDGER_RETENTION_HOURS', '192')))
REWRITE_REJECTION_ATTEMPT_LIMIT = max(1, int(os.getenv('REWRITE_REJECTION_ATTEMPT_LIMIT', '3')))
_REWRITE_LEDGER: dict[str, dict[str, Any]] | None = None
_REWRITE_LEDGER_LOCK = threading.Lock()
REWRITE_LEDGER_HELD: dict[str, dict[str, Any]] = {}


def candidate_identity(candidate: Any) -> str:
    """Stable identity of a candidate: its own source URL, fragment included.

    canonicalise_url() drops the fragment, which is right for ordinary pages
    but wrong for live service pages, where every alert shares one page URL and
    the fragment (#live-<hash>) is the only thing telling two alerts apart.
    """
    raw = str(getattr(candidate, 'source_url', '') or '').strip()
    if not raw:
        return ''
    fragment = urlparse(raw).fragment.strip()
    base = canonicalise_url(raw).rstrip('/')
    return f'{base}#{fragment}' if fragment else base


def _identity_of_url(url: str) -> str:
    return candidate_identity(type('_U', (), {'source_url': url})())


def candidate_source_identities(candidate: Any) -> set[str]:
    urls = {candidate_identity(candidate)}
    for item in getattr(candidate, 'related_sources', None) or []:
        if isinstance(item, dict) and item.get('url'):
            urls.add(_identity_of_url(str(item['url'])))
    urls.discard('')
    return urls


def candidate_text_fingerprint(candidate: Any) -> str:
    text = normalise_ws(' '.join(
        str(getattr(candidate, name, '') or '')
        for name in ('source_title', 'source_summary', 'source_body_excerpt')
    )).casefold()
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def reset_rewrite_ledger() -> None:
    """Forget the in-memory ledger so the next use reloads it from disk."""
    global _REWRITE_LEDGER
    with _REWRITE_LEDGER_LOCK:
        _REWRITE_LEDGER = None
        REWRITE_LEDGER_HELD.clear()


def load_rewrite_ledger() -> dict[str, dict[str, Any]]:
    global _REWRITE_LEDGER
    with _REWRITE_LEDGER_LOCK:
        if _REWRITE_LEDGER is not None:
            return _REWRITE_LEDGER
        entries: dict[str, dict[str, Any]] = {}
        try:
            payload = json.loads(REWRITE_LEDGER_FILE.read_text(encoding='utf-8'))
            raw = payload.get('entries', {}) if isinstance(payload, dict) else {}
            if isinstance(raw, dict):
                entries = {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            # A missing or unreadable ledger must never stop the newsroom: the
            # worst case is one run of the old behaviour, after which it is rebuilt.
            entries = {}
        cutoff = utc_now() - timedelta(hours=REWRITE_LEDGER_RETENTION_HOURS)
        kept = {}
        for key, entry in entries.items():
            seen = parse_datetime(entry.get('last_attempt_at'))
            if seen is not None and seen >= cutoff:
                kept[key] = entry
        _REWRITE_LEDGER = kept
        return _REWRITE_LEDGER


def save_rewrite_ledger() -> None:
    ledger = load_rewrite_ledger()
    with _REWRITE_LEDGER_LOCK:
        payload = {
            'schema_version': 1,
            'updated_at': iso_utc(utc_now()),
            'retention_hours': REWRITE_LEDGER_RETENTION_HOURS,
            'rejection_attempt_limit': REWRITE_REJECTION_ATTEMPT_LIMIT,
            'count': len(ledger),
            'entries': {key: ledger[key] for key in sorted(ledger)},
        }
    write_json_atomic(REWRITE_LEDGER_FILE, payload)


def rewrite_outcome_for_reason(reason: str) -> str:
    """Provider failures and reports awaiting source text can be retried."""
    low = str(reason or '').casefold()
    if low.startswith(('openai', 'claude', 'worker crashed', 'waiting for source text:')):
        return 'failed'
    return 'rejected'


NEWSROOM_RETRY_POLICY_EPOCH = '2026-10-11-unblock-source-attributed-v1'
OVERLAP_REBUILD_POLICY_EPOCH = '2026-10-19-fact-notes-v1'


# 23 Nov 2026: the switch to Claude went through two faults before rewrites
# worked (the undefined `publishable` flag, then thinking eating the token
# budget). Every story rejected while those faults were live was turned down
# by the faults, not on its merits, so each gets one fresh set of attempts.
# v2, 24 Nov 2026: the editor switched rewrites back to OpenAI. Everything
# Claude rejected from 17:00 on 23 Nov until the switch back (including
# borough-name fidelity misfires and Rochdale AFC marked non-local) gets one
# fresh set of attempts with OpenAI. Entries reopened under v1 qualify again.
CLAUDE_SWITCH_RETRY_EPOCH = '2026-11-24-claude-era-v2'
CLAUDE_SWITCH_FAULT_WINDOW = ('2026-11-23T17:00:00', '2026-11-24T10:00:00')


def _claude_switch_retry(entry: dict[str, Any]) -> bool:
    """Reopen a rejection made while the Claude-switch faults were live, once."""
    last = str(entry.get('last_attempt_at') or '')
    return (
        entry.get('outcome') == 'rejected'
        and entry.get('claude_switch_epoch') != CLAUDE_SWITCH_RETRY_EPOCH
        and CLAUDE_SWITCH_FAULT_WINDOW[0] <= last < CLAUDE_SWITCH_FAULT_WINDOW[1]
    )


# 24 Nov 2026: unsupported names, dates, years, figures and weekdays are now
# cut from a draft instead of rejecting it (editorial_upgrade.STRIPPABLE_ISSUE_
# PREFIXES). 33 stories in the ledger were rejected for exactly those reasons,
# most with all attempts spent; each gets one fresh set under the new rule.
STRIP_RULE_RETRY_EPOCH = '2026-11-24-strip-not-reject-v1'
STRIP_RULE_REASONS = (
    'Source fidelity: the name(s)', 'Source fidelity: the date(s)', 'Source fidelity: the figure(s)',
    'unsupported calendar year', 'Weekday does not match',
)


def _strip_rule_retry(entry: dict[str, Any]) -> bool:
    """Reopen a rejection the strip-not-reject rule would now publish, once."""
    return (
        entry.get('outcome') == 'rejected'
        and entry.get('strip_rule_epoch') != STRIP_RULE_RETRY_EPOCH
        and any(marker in str(entry.get('reason') or '') for marker in STRIP_RULE_REASONS)
    )


def _overlap_rebuild_retry(entry: dict[str, Any]) -> bool:
    """Reopen held copying failures once after introducing the fact-note rebuild."""
    return (
        entry.get('outcome') == 'rejected'
        and 'long verbatim source passage' in str(entry.get('reason') or '')
        and entry.get('overlap_rebuild_epoch') != OVERLAP_REBUILD_POLICY_EPOCH
    )



def record_rewrite_attempt(candidate: Any, outcome: str, reason: str = '') -> None:
    """Remember what happened to this candidate's source material."""
    identity = candidate_identity(candidate)
    if not identity:
        return
    ledger = load_rewrite_ledger()
    now = iso_utc(utc_now())
    with _REWRITE_LEDGER_LOCK:
        entry = ledger.get(identity) or {'first_attempt_at': now, 'attempts': 0, 'urls': []}
        new_material = bool(
            candidate_source_identities(candidate) - set(entry.get('urls') or [])
            or (
                entry.get('text_fingerprint')
                and entry['text_fingerprint'] != candidate_text_fingerprint(candidate)
            )
        )
        policy_retry = (
            str(entry.get('outcome') or '') == 'rejected'
            and 'quality gate after' in str(entry.get('reason') or '')
            and entry.get('policy_epoch') != NEWSROOM_RETRY_POLICY_EPOCH
        )
        if new_material or entry.get('outcome') != outcome or policy_retry or _overlap_rebuild_retry(entry) or _claude_switch_retry(entry) or _strip_rule_retry(entry):
            # Updated source material or a changed rewrite policy gets a
            # bounded fresh attempt, not an infinite retry on each run.
            entry['attempts'] = 0
        entry['policy_epoch'] = NEWSROOM_RETRY_POLICY_EPOCH
        entry['overlap_rebuild_epoch'] = OVERLAP_REBUILD_POLICY_EPOCH
        entry['claude_switch_epoch'] = CLAUDE_SWITCH_RETRY_EPOCH
        entry['strip_rule_epoch'] = STRIP_RULE_RETRY_EPOCH
        entry['attempts'] = int(entry.get('attempts') or 0) + 1
        entry['last_attempt_at'] = now
        entry['outcome'] = outcome
        entry['reason'] = str(reason or '')[:160]
        entry['title'] = normalise_ws(str(getattr(candidate, 'source_title', '') or ''))[:140]
        entry['source_name'] = str(getattr(candidate, 'source_name', '') or '')[:80]
        entry['category'] = str(getattr(candidate, 'category', '') or '')
        entry['text_fingerprint'] = candidate_text_fingerprint(candidate)
        entry['urls'] = sorted(set(entry.get('urls') or []) | candidate_source_identities(candidate))
        ledger[identity] = entry


def rewrite_ledger_block_reason(candidate: Any) -> str:
    """Why the ledger holds this candidate back, or '' when it may be attempted."""
    identity = candidate_identity(candidate)
    if not identity:
        return ''
    entry = load_rewrite_ledger().get(identity)
    if not entry:
        return ''
    outcome = str(entry.get('outcome') or '')
    if outcome == 'failed':
        return ''
    # The editor already published this story; editorial_twins.py removed the
    # pipeline's copy and marked its source. New related links do not reopen it.
    if outcome == 'editorial_twin':
        return f'already covered by the editor: {entry.get("reason") or ""}'.rstrip(': ')
    if candidate_source_identities(candidate) - set(entry.get('urls') or []):
        return ''
    # A corrected or substantively updated source deserves reconsideration;
    # repeated unchanged rejections still exhaust the normal attempt limit.
    if (entry.get('outcome') == 'rejected' and entry.get('text_fingerprint')
            and entry['text_fingerprint'] != candidate_text_fingerprint(candidate)):
        return ''
    reason = str(entry.get('reason') or '')
    if outcome == 'rejected' and 'quality gate after' in reason and entry.get('policy_epoch') != NEWSROOM_RETRY_POLICY_EPOCH:
        return ''  # One bounded reattempt after today's rewrite-policy fix.
    if _overlap_rebuild_retry(entry):
        return ''
    if _claude_switch_retry(entry):
        return ''
    if _strip_rule_retry(entry):
        return ''
    if outcome == 'published':
        return 'already published from this source material'
    # Recovery exhausted: the story was published and then vanished from the
    # feed more than twice. The attempt count resets whenever the outcome
    # changes, so it cannot be what holds this back; the reason does.
    if outcome == 'rejected' and reason.startswith('missing from feed after repeated publication attempts'):
        return f'already rejected: {reason}'
    if int(entry.get('attempts') or 0) < REWRITE_REJECTION_ATTEMPT_LIMIT:
        return ''
    return f'already rejected: {reason}' if reason else 'already rejected'


def source_material_changed_since_last_attempt(candidate: Any) -> bool:
    """True when the source text differs from what the last attempt was given.

    Used by the live-update bypass, which previously compared the source with
    the PUBLISHED copy: any figure the rewrite left out counted as "new facts"
    for ever, so an unchanged page was rewritten on every run.
    """
    entry = load_rewrite_ledger().get(candidate_identity(candidate))
    if not entry:
        return True
    if str(entry.get('outcome') or '') == 'failed':
        return True
    return str(entry.get('text_fingerprint') or '') != candidate_text_fingerprint(candidate)


def _note_ledger_hold(candidate: Any, why: str) -> None:
    identity = candidate_identity(candidate)
    entry = load_rewrite_ledger().get(identity) or {}
    with _REWRITE_LEDGER_LOCK:
        REWRITE_LEDGER_HELD[identity] = {
            'url': identity,
            'title': normalise_ws(str(getattr(candidate, 'source_title', '') or ''))[:140],
            'source_name': str(getattr(candidate, 'source_name', '') or '')[:80],
            'held_because': why,
            'outcome': str(entry.get('outcome') or ''),
            'attempts': int(entry.get('attempts') or 0),
            'last_attempt_at': str(entry.get('last_attempt_at') or ''),
        }


def existing_article_for_candidate(candidate: Any, existing_by_story: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Find the stored article a candidate already produced, by source URL.

    The story-key lookup cannot do this for automated stories (see the ledger
    note above), so match on the URLs the article itself records.

    Only the article's PRIMARY source URL proves identity on its own. A URL in
    source_urls is often just corroboration -- and cross-referencing sometimes
    attaches an unrelated page (a publisher's "latest news" sidebar headline).
    Treating every secondary URL as identity made a later, different story on
    that URL adopt the old article's key, slug, id and first-publication date
    and overwrite it: measured 6 Nov 2026, four live pages carried a different
    story from their URL (a school bomb-threat page became a shop opening, a
    pub-closures page became a £2.24m regeneration grant, two Rochdale AFC
    pages). Each new story was also hidden from the homepage under the old
    date. A secondary-URL match therefore counts only when the text matcher
    agrees it is the same story.
    """
    wanted = candidate_identity(candidate)
    if not wanted:
        return None
    secondary_match: dict[str, Any] | None = None
    for article in existing_by_story.values():
        if not isinstance(article, dict):
            continue
        primary = article.get('source_url')
        if primary and _identity_of_url(str(primary)) == wanted:
            return article
        if secondary_match is not None:
            continue
        secondary = list(article.get('source_urls') or [])
        if any(url and _identity_of_url(str(url)) == wanted for url in secondary):
            if same_story(candidate, article):
                secondary_match = article
    return secondary_match


# New articles folded into an existing page this run (same_event).
SAME_EVENT_FOLDS: list[dict[str, Any]] = []

FINAL_GATE_RETIRED_AT = '2026-10-12T00:00:00Z'
# Stories lost before this time were absorbed by a Morning Briefing during
# manual-article fold-in (story_identity.same_story had no briefing guard),
# then logged as missing from the feed. Each is reopened once after the fix.
BRIEFING_ABSORB_FIXED_AT = '2026-11-16T20:00:00Z'
# Rewrites lost before this time to the post-rewrite locality check (source
# named the town, the rewrite did not) are reopened once after the fix.
LOCALITY_EVIDENCE_FIXED_AT = '2026-11-17T14:00:00Z'


def reconcile_rewrite_ledger_with_feed(articles: list[dict[str, Any]]) -> dict[str, int]:
    """Unstick source material labelled published but absent from the archive.

    A later gate or overlapping writer can remove a draft after the rewrite
    worker recorded a successful publication. A published ledger marker must
    never permanently suppress a story which is absent from articles.json.
    At most two bounded recovery attempts are made for identical material.
    The existing full article and takedown gates still decide publication.
    """
    ledger = load_rewrite_ledger()
    present = {
        _identity_of_url(str(url))
        for article in articles
        for url in [article.get('source_url'), *(article.get('source_urls') or []),
                    *(article.get('absorbed_source_urls') or [])]
        if url
    }
    blocklist = load_story_blocklist()
    diagnostics = {'covered_by_existing_story': 0, 'missing_from_feed': 0, 'queued_for_retry': 0,
                   'recovery_limit_reached': 0, 'deliberately_blocked': 0,
                   'reopened_after_evidence_fix': 0,
                   'reopened_verified_official_notices': 0,
                    'reopened_after_final_gate_removal': 0,
                    'reopened_after_briefing_absorb_fix': 0,
                    'reopened_after_locality_fix': 0}
    changed = False
    with _REWRITE_LEDGER_LOCK:
        for identity, entry in ledger.items():
            sources = {
                _identity_of_url(str(url))
                for url in [identity, *(entry.get('urls') or [])]
                if url
            }
            # Source material the feed carries inside an existing story was
            # covered, not lost: stop retrying it.
            if (entry.get('outcome') in {'rejected', 'failed'}
                    and str(entry.get('reason') or '').startswith((
                        'missing from feed after repeated publication attempts',
                        'recorded published but missing from feed'))
                    and sources & present):
                entry['outcome'] = 'published'
                entry['reason'] = 'covered by an existing story'
                diagnostics['covered_by_existing_story'] += 1
                changed = True
                continue
            # Recover exactly the council traffic records previously lost to
            # hallucinated/model-mismatched evidence quotes. A single retry
            # is allowed after the structured official-record verifier lands.
            # A blocked story is never reopened.
            official_notice = (
                str(identity).startswith((
                    'https://www.rochdale.gov.uk/directory-record/',
                    'https://rochdale.gov.uk/directory-record/',
                ))
                and ('roadworks' in str(entry.get('title') or '').lower()
                     or 'temporary prohibition' in str(entry.get('title') or '').lower())
            )
            missing_publication = (
                entry.get('outcome') == 'published'
                and _identity_of_url(str(identity)) not in present
            ) or (
                entry.get('outcome') == 'rejected'
                and str(entry.get('reason') or '').startswith(
                    'missing from feed after repeated publication attempts'
                )
            )
            if (official_notice and missing_publication
                    and entry.get('structured_official_notice_recovery') != 1):
                probe = {
                    'title': entry.get('title') or '',
                    'source_name': entry.get('source_name') or '',
                    'source_url': identity,
                }
                if not is_blocked_article(probe, blocklist):
                    entry['outcome'] = 'failed'
                    entry['reason'] = 'retry with exact council fields review'
                    entry['recovery_attempts'] = 0
                    entry['structured_official_notice_recovery'] = 1
                    diagnostics['reopened_verified_official_notices'] += 1
                    changed = True
                    continue
            # Prior runs labelled nine actual rewrites 'published' before the
            # downstream source-evidence gate discarded them. Eight exhausted
            # the two retries; reopen those one time when the evidence pipeline
            # fix deploys, without resetting normal editorial rejections.
            if (
                entry.get('outcome') == 'rejected'
                and str(entry.get('reason') or '').startswith(
                    'missing from feed after repeated publication attempts'
                )
                and entry.get('evidence_recovery_policy') != 1
            ):
                entry['outcome'] = 'failed'
                entry['reason'] = 'one-time recheck after publication evidence fix'
                entry['recovery_attempts'] = 0
                entry['evidence_recovery_policy'] = 1
                diagnostics['reopened_after_evidence_fix'] += 1
                changed = True
                continue
            # A retired final publication gate previously removed successful
            # drafts after the rewrite ledger marked them published. Reopen
            # those absent records ONCE under the new policy, even if the old
            # evidence-retry budget was exhausted. Never reopen takedowns.
            # Only for records from before that gate was retired (11 Oct
            # 2026): applied to new records too, it gave every missing story an
            # extra unbounded-looking reopen ahead of the normal two retries.
            if (missing_publication and entry.get('final_gate_removal_recovery') != 1
                    and str(entry.get('first_attempt_at') or '') < FINAL_GATE_RETIRED_AT):
                probe = {
                    'title': entry.get('title') or '',
                    'source_name': entry.get('source_name') or '',
                    'source_url': identity,
                }
                if not is_blocked_article(probe, blocklist):
                    entry['outcome'] = 'failed'
                    entry['reason'] = 'one-time retry after secondary publication gate removal'
                    entry['recovery_attempts'] = 0
                    entry['final_gate_removal_recovery'] = 1
                    diagnostics['reopened_after_final_gate_removal'] += 1
                    changed = True
                    continue
            # Reopen ONCE every story lost to the briefing-absorption bug
            # (16 Nov 2026), including those whose retries were exhausted or
            # that were written off as merged into another story. A genuine
            # duplicate simply merges again and is recorded again.
            lost_reason = str(entry.get('reason') or '')
            if (entry.get('outcome') == 'rejected'
                    and (lost_reason.startswith('missing from feed after repeated publication attempts')
                         or lost_reason.startswith('not in the feed after rewrite'))
                    and entry.get('briefing_absorb_recovery') != 1
                    and str(entry.get('last_attempt_at') or '') < BRIEFING_ABSORB_FIXED_AT
                    and _identity_of_url(str(identity)) not in present):
                probe = {
                    'title': entry.get('title') or '',
                    'source_name': entry.get('source_name') or '',
                    'source_url': identity,
                }
                if not is_blocked_article(probe, blocklist):
                    entry['outcome'] = 'failed'
                    entry['reason'] = 'one-time retry after briefing-absorption fix'
                    entry['recovery_attempts'] = 0
                    entry['briefing_absorb_recovery'] = 1
                    diagnostics['reopened_after_briefing_absorb_fix'] += 1
                    changed = True
                    continue
            if (entry.get('outcome') == 'rejected'
                    and lost_reason.startswith('not in the feed after rewrite')
                    and entry.get('locality_evidence_recovery') != 1
                    and str(entry.get('last_attempt_at') or '') < LOCALITY_EVIDENCE_FIXED_AT
                    and _identity_of_url(str(identity)) not in present):
                probe = {
                    'title': entry.get('title') or '',
                    'source_name': entry.get('source_name') or '',
                    'source_url': identity,
                }
                if not is_blocked_article(probe, blocklist):
                    entry['outcome'] = 'failed'
                    entry['reason'] = 'one-time retry after locality-evidence fix'
                    entry['recovery_attempts'] = 0
                    entry['locality_evidence_recovery'] = 1
                    diagnostics['reopened_after_locality_fix'] += 1
                    changed = True
                    continue
            if entry.get('outcome') != 'published':
                continue
            if sources & present:
                continue
            probe = {
                'title': entry.get('title') or '',
                'source_name': entry.get('source_name') or '',
                'source_url': identity,
            }
            if is_blocked_article(probe, blocklist):
                diagnostics['deliberately_blocked'] += 1
                continue
            diagnostics['missing_from_feed'] += 1
            attempts = int(entry.get('recovery_attempts') or 0)
            if attempts >= 2:
                entry['outcome'] = 'rejected'
                entry['reason'] = 'missing from feed after repeated publication attempts; review required'
                diagnostics['recovery_limit_reached'] += 1
            else:
                entry['outcome'] = 'failed'
                entry['reason'] = 'recorded published but missing from feed; retry with current checks'
                entry['recovery_attempts'] = attempts + 1
                diagnostics['queued_for_retry'] += 1
            changed = True
    if changed:
        save_rewrite_ledger()
    return diagnostics


def candidate_is_rewrite_eligible(candidate: Candidate, existing_by_story: dict[str, dict[str, Any]]) -> bool:
    """Decide whether a clustered candidate earns one of the run's rewrite slots.

    A story that is already published stays published exactly as it is; it is
    only re-attempted when the house style version changes or when the
    candidate brings a source URL the article has never seen (i.e. genuinely
    new material arrived).

    There is deliberately NO "under 200 words" re-eligibility rule here.
    length_budget() intentionally produces short briefs (as few as 50 body
    words) from thin sources, so a word-count threshold re-queued the same
    correctly-sized briefs for a fresh rewrite on every 15-minute run: each
    rewrite produced a slightly different headline, which changed the slug,
    which orphaned the old article page (median measured page lifespan on the
    live site: 4.3 hours). A short article only genuinely improves when MORE
    source material arrives, and that is exactly the new-source-URL check.
    """
    if is_non_article_service_page(candidate.source_url):
        return False
    if (is_job_or_career_post(candidate) or is_classified_listing_post(candidate)):
        return False
    candidate.story_key = candidate.story_key or build_story_key(candidate)
    held = rewrite_ledger_block_reason(candidate)
    if held:
        _note_ledger_hold(candidate, held)
        return False
    existing_article = existing_by_story.get(candidate.story_key)
    if existing_article is None:
        # Stored keys are recomputed from the rewritten text, so fall back to
        # the article's own source URLs before deciding this story is new.
        existing_article = existing_article_for_candidate(candidate, existing_by_story)
        if existing_article is not None and existing_article.get('story_key'):
            # Adopt the stored key so a legitimate re-attempt (new source URL)
            # keeps the published slug, id and first-publication time.
            candidate.story_key = str(existing_article['story_key'])
    if existing_article is None:
        return True
    if existing_article.get('editorial_lock'):
        known_urls = {canonicalise_url(url) for url in existing_article.get('source_urls', []) if url}
        if existing_article.get('source_url'):
            known_urls.add(canonicalise_url(existing_article.get('source_url')))
        candidate_url = canonicalise_url(candidate.source_url)
        return bool(candidate_url and candidate_url not in known_urls)
    # A new house-style revision alone must not requeue old reporting.
    # Preserve published URLs and historical content unless new sources
    # arrive or an editor explicitly issues a correction. Otherwise a
    # prompt update can regenerate thousands of old articles needlessly.
    known_urls = {canonicalise_url(url) for url in existing_article.get('source_urls', []) if url}
    primary_url = canonicalise_url(str(existing_article.get('source_url') or ''))
    if primary_url:
        known_urls.add(primary_url)
    candidate_urls = {canonicalise_url(candidate.source_url), *{canonicalise_url(item.get('url', '')) for item in candidate.related_sources if item.get('url')}}
    return bool(candidate_urls - known_urls)

# The wrappers in run_fast_local_pipeline / run_newspaper_pipeline replace
# core.candidate_is_rewrite_eligible with age and locality layers. A must-cover
# story only needs the essential checks, so keep the original by name.
_BASE_REWRITE_ELIGIBLE = candidate_is_rewrite_eligible

# Display names for publishers whose domain stem doesn't title-case nicely.
PUBLISHER_DISPLAY_NAMES = {
    'bbc.co.uk': 'BBC News',
    'bbc.com': 'BBC News',
    'manchestereveningnews.co.uk': 'Manchester Evening News',
    'theoldhamtimes.co.uk': 'The Oldham Times',
    'burytimes.co.uk': 'Bury Times',
    'rochdaleafc.co.uk': 'Rochdale AFC',
    'hornetsrugbyleague.co.uk': 'Rochdale Hornets',
    'rochdale.gov.uk': 'Rochdale Borough Council',
    'gmp.police.uk': 'Greater Manchester Police',
    'manchesterfire.gov.uk': 'Greater Manchester Fire and Rescue Service',
    'rochvalleyradio.com': 'Roch Valley Radio',
    'independent.co.uk': 'The Independent',
    'theguardian.com': 'The Guardian',
    'telegraph.co.uk': 'The Telegraph',
    'itv.com': 'ITV News',
    'sky.com': 'Sky News',
    'granadareports.itv.com': 'ITV Granada Reports',
    'tfgm.com': 'Transport for Greater Manchester',
    'northernrailway.co.uk': 'Northern',
    'nationalhighways.co.uk': 'National Highways',
}


def publisher_display_name(url: str, fallback: str = '') -> str:
    """Human-readable publisher name for attribution, derived from the URL.

    Google News often reports a bare host (``facebook.com``) as the source
    name. Once a wrapper has been resolved to the publisher's own article that
    name is wrong, so the resolved domain becomes the source of truth.
    """
    domain = domain_of(url)
    if not domain:
        return normalise_ws(fallback)
    if domain in PUBLISHER_DISPLAY_NAMES:
        return PUBLISHER_DISPLAY_NAMES[domain]
    stem = domain.rsplit('.co.uk', 1)[0].rsplit('.com', 1)[0].rsplit('.org', 1)[0]
    stem = stem.split('.')[-1].replace('-', ' ').strip()
    return stem.title() if stem else normalise_ws(fallback)


def _name_is_bare_domain(name: str) -> bool:
    text = normalise_ws(name)
    return bool(text) and ' ' not in text and '.' in text


def apply_google_news_resolution(candidates: list[Candidate]) -> dict[str, int]:
    """Turn Google News wrapper candidates into real publisher records.

    This is the fix for the pipeline's biggest loss: an unresolved wrapper
    carries only a headline, so the editorial gate correctly refuses to write
    from it and the story is discarded. Resolving the link to the publisher's
    own article means page_metadata() can then fetch the real body text, and
    the story becomes publishable — with correct attribution and a real link
    instead of a news.google.com redirect.
    """
    stats = {"wrappers": 0, "resolved": 0, "text_recovered": 0, "reattributed": 0, "images_found": 0}
    wrappers = [c for c in candidates if is_google_wrapper(c.source_url)]
    stats["wrappers"] = len(wrappers)
    if not wrappers:
        return stats

    mapping = resolve_wrappers((c.source_url for c in wrappers), logger=log)
    if not mapping:
        return stats

    for candidate in wrappers:
        real_url = mapping.get(candidate.source_url)
        if not real_url or is_disallowed_image_source(real_url):
            continue
        if source_is_denied(candidate.source_name, real_url):
            continue
        candidate.google_news_url = candidate.source_url
        candidate.source_url = canonicalise_url(real_url)
        stats["resolved"] += 1
        # The RSS <source> name is frequently a bare host (e.g. "facebook.com")
        # or names an aggregator rather than the publisher that owns the
        # article and its photograph. Now that the real article URL is known,
        # attribute to that publisher, so the image credit, the byline and the
        # source link all point at the same place.
        resolved_name = publisher_display_name(candidate.source_url, candidate.source_name)
        if resolved_name and (
            _name_is_bare_domain(candidate.source_name)
            or not candidate.source_name
            or domain_of(candidate.google_news_url) == domain_of(candidate.source_name)
        ):
            candidate.source_name = resolved_name
            stats["reattributed"] += 1
        # Now that we have the publisher's own URL, fetch the article itself.
        # Without this the candidate still has only a headline.
        if len(candidate.source_body_excerpt) >= 700:
            continue
        try:
            meta = page_metadata(candidate.source_url)
        except Exception as exc:
            log.debug('Publisher article fetch failed for %s: %s', candidate.source_url, exc)
            continue
        body = normalise_ws(meta.get('body_excerpt'))
        if len(body) > len(candidate.source_body_excerpt):
            candidate.source_body_excerpt = body
            stats["text_recovered"] += 1
        if len(normalise_ws(meta.get('description'))) > len(candidate.source_summary):
            candidate.source_summary = normalise_ws(meta['description'])
        if meta.get('image') and not candidate.image_candidate_url:
            candidate.image_candidate_url = meta['image']
            stats["images_found"] += 1
        publisher = normalise_ws(meta.get('title'))
        if publisher and len(publisher) > len(candidate.source_title):
            candidate.source_title = publisher
    log.info(
        'Google News wrappers: %d seen, %d resolved, %d gained article text, '
        '%d gained a publisher image, %d re-attributed to the real publisher.',
        stats["wrappers"], stats["resolved"], stats["text_recovered"],
        stats["images_found"], stats["reattributed"],
    )
    return stats


def main() -> int:
    global BENCHED_DOMAINS
    BENCHED_DOMAINS = load_benched_domains()
    if BENCHED_DOMAINS:
        log.info('Skipping %d domain(s) benched by earlier runs: %s',
                 len(BENCHED_DOMAINS), ', '.join(sorted(BENCHED_DOMAINS)))
    log.info('Starting Rochdale Daily 15-minute pipeline')
    reset_rewrite_ledger()
    load_rewrite_ledger()
    existing = recent_existing_articles()
    ledger_integrity = reconcile_rewrite_ledger_with_feed(existing)
    if ledger_integrity['missing_from_feed']:
        log.warning('Ledger/feed mismatch: %s', ledger_integrity)
    # Build the "already published" lookup from each article's STORED story key,
    # not a freshly recomputed one. Recomputing from current (mutable) content
    # let a story whose headline had drifted since publication compute a key
    # that collided with an unrelated article's recomputed key - fusing two
    # different stories (and, in one live case, merging several unrelated deaths
    # into one article). The merge loop below was already hardened to trust the
    # stored key for this exact reason; this lookup must use the same rule so
    # eligibility and slug-preservation match on stable identity too. Falls back
    # to a computed key only for a record that has none yet.
    existing_by_story = {
        (str(item.get('story_key') or '') or build_story_key(item)): item
        for item in existing
    }
    collector_counts: dict[str, int] = {}
    collector_errors: dict[str, str] = {}
    x_social_records = collect_x_social_records()
    facebook_social_records = collect_facebook_social_records()
    batches = {'rss_and_google_news': safe_collect('rss_and_google_news', collect_rss_candidates, collector_counts, collector_errors), 'website_discovery': safe_collect('website_discovery', collect_discovery_candidates, collector_counts, collector_errors), 'aggregator_discovery': safe_collect('aggregator_discovery', collect_aggregator_candidates, collector_counts, collector_errors), 'live_service_pages': safe_collect('live_service_pages', collect_live_page_candidates, collector_counts, collector_errors), 'facebook_events': [], 'facebook_official': safe_collect('facebook_official', collect_facebook_candidates, collector_counts, collector_errors), 'x_official': safe_collect('x_official', collect_x_candidates, collector_counts, collector_errors), 'environment_agency': safe_collect('environment_agency', collect_environment_agency_flood_candidates, collector_counts, collector_errors), 'gmp_email_releases': safe_collect('gmp_email_releases', collect_gmp_email_candidates, collector_counts, collector_errors), 'food_hygiene': safe_collect('food_hygiene', collect_food_hygiene_candidates, collector_counts, collector_errors), 'inspection_registers': safe_collect('inspection_registers', collect_register_candidates, collector_counts, collector_errors), 'primary_data': safe_collect('primary_data', collect_primary_data_candidates, collector_counts, collector_errors)}
    raw_candidates_all = [candidate for batch in batches.values() for candidate in batch]
    rejected_job_candidates = [candidate for candidate in raw_candidates_all if (is_job_or_career_post(candidate) or is_classified_listing_post(candidate))]
    raw_candidates = [candidate for candidate in raw_candidates_all if not (is_job_or_career_post(candidate) or is_classified_listing_post(candidate))]
    google_resolution_stats = apply_google_news_resolution(raw_candidates)
    # MEN MyRochdale newsletter: stories to run, not leads. They take their own
    # path - no reservoir age window, no locality wrappers, no selection cap.
    must_cover_candidates = safe_collect('men_newsletter', collect_men_newsletter_candidates, collector_counts, collector_errors)
    if must_cover_candidates:
        apply_google_news_resolution(must_cover_candidates)
        for candidate in must_cover_candidates:
            record_men_newsletter_outcome(candidate, 'found')
            if MEN_NEWSLETTER_LEDGER is not None:
                row = MEN_NEWSLETTER_LEDGER.record({'headline': candidate.newsletter_headline, 'received_at': iso_utc(utc_now())})
                row['resolved_url'] = candidate.source_url
                row['resolved_title'] = candidate.source_title
    candidates = deduplicate_and_cross_reference(raw_candidates)
    correlate_social_context(candidates, x_social_records + facebook_social_records)
    log.info('Candidate volume: %d raw items -> %d story clusters', len(raw_candidates), len(candidates))
    api_key = os.getenv('OPENAI_API_KEY')
    run_limit = MAX_AI_ARTICLES_INITIAL if len(existing) < MIN_LIVE_STORIES else MAX_AI_ARTICLES_PER_RUN
    eligible_candidates = [
        candidate for candidate in candidates
        if candidate_is_rewrite_eligible(candidate, existing_by_story)
    ]
    effective_limit = min(len(eligible_candidates), max(run_limit, MIN_BALANCED_SELECTION_LIMIT))
    must_cover_selected: list[Candidate] = []
    existing_records = list(existing)
    reconciled = reconcile_men_newsletter_ledger(existing_records)
    removed_slugs = list(load_story_blocklist().get('slugs', []))
    approved_ids = story_checks.fetch_newsletter_approvals() if must_cover_candidates else set()
    if approved_ids is None:
        log.warning('MEN MyRochdale newsletter: editor approvals could not be read; court stories stay held this run')
    if reconciled:
        log.info('MEN MyRochdale newsletter ledger: %d story record(s) re-pointed after their article was removed', reconciled)
    for candidate in must_cover_candidates:
        status, reason, slug = must_cover_block(candidate, existing_by_story, existing_records, removed_slugs, approved_ids)
        if not status:
            # Two newsletter stories on one incident (the gas-leak crash ran as
            # two headlines on 2 Nov) are written once.
            twin = next((other for other in must_cover_selected
                         if canonicalise_url(other.source_url) == canonicalise_url(candidate.source_url)
                         or men_newsletter.is_match(candidate.newsletter_headline, other.source_title)
                         or men_newsletter.is_match(other.newsletter_headline, candidate.source_title)), None)
            if twin is not None:
                status, reason = 'already_covered', f'same story as newsletter headline "{twin.newsletter_headline[:80]}" this run'
        if status:
            record_men_newsletter_outcome(candidate, status, reason, slug)
            continue
        must_cover_selected.append(candidate)
    immediate_selected = immediate_first(eligible_candidates, must_cover_selected)
    if immediate_selected:
        log.info('Immediate news first: %s', [c.source_title for c in immediate_selected])
    must_cover_selected.extend(immediate_selected)
    selected_candidates, selection_diagnostics = select_with_must_cover(
        eligible_candidates, must_cover_selected, balanced_select,
        limit=effective_limit, max_per_source=MAX_SELECTED_PER_SOURCE, max_per_category=MAX_SELECTED_PER_CATEGORY,
    )
    log.info('Balanced selection: %d eligible -> %d selected; categories=%s; wards=%s', len(eligible_candidates), len(selected_candidates), selection_diagnostics.get('selected_categories', []), selection_diagnostics.get('selected_wards', []))
    new_articles: list[dict[str, Any]] = []
    skipped = 0
    attempt_reasons: dict[int, list[str]] = {}
    article_candidates: list[tuple[dict[str, Any], Candidate]] = []

    def process_candidate(candidate: Candidate) -> dict[str, Any] | None:
        _REWRITE_SKIP_CAPTURE.reasons = attempt_reasons.setdefault(id(candidate), [])
        # The rewrite engine is provider-agnostic over the OpenAI protocol.
        # Set OPENAI_BASE_URL to point the same client at any OpenAI-compatible
        # endpoint -- Cloudflare Workers AI (free Llama), Groq, Gemini's compat
        # layer -- with no other change. The key in OPENAI_API_KEY is then that
        # provider's token. Left unset, it is ordinary OpenAI as before.
        worker_client = None
        if api_key:
            base_url = os.getenv('OPENAI_BASE_URL', '').strip()
            client_options: dict[str, Any] = {'api_key': api_key}
            if base_url:
                client_options['base_url'] = base_url
            # LLM_PROVIDER=anthropic: same requests, sent to Claude instead.
            client_options.update(editorial_upgrade.provider_client_options())
            # OpenAI's default HTTP timeout is much longer than the fast
            # newsroom's deadline. Bound requests in that lane so one stalled
            # provider call does not prevent every successful draft publishing.
            timeout_setting = os.getenv('OPENAI_REQUEST_TIMEOUT_SECONDS', '').strip()
            retry_setting = os.getenv('OPENAI_MAX_RETRIES', '').strip()
            if timeout_setting:
                client_options['timeout'] = max(1.0, float(timeout_setting))
            if retry_setting:
                client_options['max_retries'] = max(0, int(retry_setting))
            worker_client = OpenAI(**client_options)
        # The model's "is this about the Rochdale borough?" veto does not apply
        # to a must-cover story: the editor has already decided it runs.
        editorial_upgrade.LOCALITY_VETO_WAIVER.active = bool(candidate.must_cover_source)
        try:
            return rewrite_candidate(candidate, worker_client)
        finally:
            editorial_upgrade.LOCALITY_VETO_WAIVER.active = False
    with ThreadPoolExecutor(max_workers=max(1, AI_WORKERS)) as executor:
        future_map = {executor.submit(process_candidate, candidate): candidate for candidate in selected_candidates}
        for future in as_completed(future_map):
            candidate = future_map[future]
            try:
                article = future.result()
                if article:
                    article = sanitise_article(article)
            except Exception as exc:
                log.exception('Rewrite failed for %s: %s', candidate.source_url, exc)
                note_rewrite_skip(f'worker crashed: {type(exc).__name__}')
                record_rewrite_attempt(candidate, 'failed', f'worker crashed: {type(exc).__name__}')
                if candidate.must_cover_source:
                    record_men_newsletter_outcome(candidate, 'rewrite_failed', f'worker crashed: {type(exc).__name__}')
                skipped += 1
                continue
            if article:
                new_articles.append(article)
                article_candidates.append((article, candidate))
                if candidate.must_cover_source:
                    record_men_newsletter_outcome(candidate, 'published', '', str(article.get('slug') or ''))
            else:
                reasons = attempt_reasons.get(id(candidate)) or []
                reason = reasons[-1] if reasons else 'no article produced (reason not reported)'
                if candidate.must_cover_source:
                    record_men_newsletter_outcome(candidate, 'rewrite_failed', reason)
                record_rewrite_attempt(candidate, rewrite_outcome_for_reason(reason), reason)
                # Every return-None path inside rewrite_candidate records its own
                # reason, so this only counts. If skipped ever exceeds the sum of
                # rewrite_skip_reasons in scraper_status.json, a path is still
                # unaccounted for (see rewrite_skips_unattributed).
                skipped += 1
    ai_count = len(selected_candidates)
    # Another outlet's report of a story already on the site joins that page
    # (its source is added) instead of opening a second page. See same_event.
    try:
        SAME_EVENT_FOLDS[:] = same_event.fold_into_published(new_articles, existing, existing_by_story)
    except Exception as exc:  # never lose a run's stories to this check
        log.error('Same-event check failed, new stories published as they are: %s', exc)
        SAME_EVENT_FOLDS[:] = []
    for fold in SAME_EVENT_FOLDS:
        log.info('Same event as a published page (%.2f): "%s" joins /articles/%s', fold['score'], fold['title'], fold['into_slug'])
    # URL stability: a story that has already been published keeps its slug,
    # id and first-publication date forever, even when the latest rewrite
    # produced a different headline. Headline drift must never change the
    # public URL of an already-indexed article page.
    for article in new_articles:
        prior = existing_by_story.get(str(article.get('story_key') or ''))
        if not prior:
            continue
        for field in ('slug', 'id'):
            if prior.get(field):
                article[field] = prior[field]
        if prior.get('first_published_at'):
            article['first_published_at'] = prior['first_published_at']
    merged: dict[str, dict[str, Any]] = {}
    for article in existing + new_articles:
        article = sanitise_article(article)
        # Trust the stored story key when one exists: recomputing identity
        # from the freshly rewritten headline made the same story oscillate
        # between keys run-to-run, splitting it into duplicates whose merge
        # then dropped one slug (and deleted its page).
        story_key = str(article.get('story_key') or '') or build_story_key(article)
        article['story_key'] = story_key
        if story_key in merged:
            merged[story_key] = merge_article_records(merged[story_key], article)
        else:
            merged[story_key] = article
    publishable_values = []
    for article in merged.values():
        if (is_job_or_career_post(article) or is_classified_listing_post(article)):
            continue
        if source_is_denied(str(article.get('source_name') or ''), str(article.get('source_url') or '')):
            continue
        published_at = parse_datetime(article.get('published_at'))
        source_kind = str(article.get('source_kind') or 'article')
        event_start = parse_datetime(article.get('event_start_at'))
        if not article_passes_locality(article):
            log.warning('Rejected non-local article after rewrite: %s', article.get('title'))
            continue
        # New candidates were already freshness-checked during collection. At
        # this stage existing records are the permanent archive and must not be
        # discarded merely because their publication date is old.
        publishable_values.append(article)
    deduped_publishable = dedupe_article_records(publishable_values)
    def publication_minimum_words(article: dict[str, Any]) -> int:
        source_kind = str(article.get('source_kind') or 'article').strip().lower()
        if source_kind == 'event':
            return 0
        if source_kind == 'live':
            return 40
        return 50

    below_publication_floor = [
        article for article in deduped_publishable
        if article_public_word_count(article) < publication_minimum_words(article)
    ]
    if below_publication_floor:
        log.warning(
            'Held back %d article(s) below the evidence-based publication minimum after merging: %s',
            len(below_publication_floor),
            '; '.join(
                f"{article.get('title') or 'Untitled'} "
                f"({article_public_word_count(article)}/{publication_minimum_words(article)} words)"
                for article in below_publication_floor[:10]
            ),
        )
    publication_ready = [
        article for article in deduped_publishable
        if article_public_word_count(article) >= publication_minimum_words(article)
    ]
    published = sorted(
        publication_ready,
        key=lambda article: parse_datetime(
            article.get('first_published_at')
            or article.get('published_at')
            or article.get('scraped_at')
        ) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    write_json_atomic(OUTPUT_FILE, published)
    # An article can be produced and still not reach the feed (locality check
    # after rewrite, the word floor). Record what actually happened, so the
    # ledger never calls something published that readers cannot see.
    published_identities: set[str] = set()
    published_refs: set[str] = set()
    for item in published:
        for url in [item.get('source_url')] + list(item.get('source_urls') or []):
            if url:
                published_identities.add(_identity_of_url(str(url)))
        for ref in (item.get('id'), item.get('slug')):
            if ref:
                published_refs.add(str(ref))
    for article, candidate in article_candidates:
        in_feed = (
            candidate_identity(candidate) in published_identities
            or str(article.get('id') or '') in published_refs
            or str(article.get('slug') or '') in published_refs
        )
        if in_feed:
            record_rewrite_attempt(candidate, 'published', '')
        else:
            record_rewrite_attempt(candidate, 'rejected', 'not in the feed after rewrite: merged into another story, or failed the post-rewrite locality or length check')
            if candidate.must_cover_source:
                record_men_newsletter_outcome(candidate, 'rewrite_failed', 'written but not in the feed: below the publication word minimum or merged away')
    save_rewrite_ledger()
    men_newsletter_status: dict[str, Any] = {}
    if MEN_NEWSLETTER_LEDGER is not None:
        MEN_NEWSLETTER_LEDGER.save(utc_now())
        men_newsletter_status = MEN_NEWSLETTER_LEDGER.summary(MEN_NEWSLETTER_ACTIVE_KEYS)
        log.info('MEN MyRochdale newsletter coverage: %d of %d stories covered; outstanding by status %s',
                 men_newsletter_status['covered'], men_newsletter_status['stories_in_window'],
                 {k: v for k, v in men_newsletter_status['by_status'].items() if k not in men_newsletter.DONE_STATUSES})
    ledger_snapshot = load_rewrite_ledger()
    ledger_outcomes = Counter(str(entry.get('outcome') or 'unknown') for entry in ledger_snapshot.values())
    source_counts: dict[str, int] = {}
    for candidate in raw_candidates:
        source_counts[candidate.source_name] = source_counts.get(candidate.source_name, 0) + 1
    published_by_category: dict[str, int] = {}
    for article in published:
        category_name = str(article.get('category') or 'news')
        published_by_category[category_name] = published_by_category.get(category_name, 0) + 1
    selected_by_category: dict[str, int] = {}
    for candidate in selected_candidates:
        selected_by_category[candidate.category] = selected_by_category.get(candidate.category, 0) + 1
    save_benched_domains(BENCHED_DOMAINS)
    write_json_atomic(STATUS_FILE, {'last_run_at': iso_utc(utc_now()), 'primary_data': dict(PRIMARY_DATA_REPORT), 'food_hygiene': dict(FOOD_HYGIENE_REPORT), 'raw_candidates_before_job_filter': len(raw_candidates_all), 'job_or_career_posts_rejected': len(rejected_job_candidates), 'raw_candidates': len(raw_candidates), 'candidate_clusters': len(candidates), 'google_news_resolution': google_resolution_stats, 'duplicates_merged': max(0, len(raw_candidates) - len(candidates)), 'attempted_rewrites': ai_count,
        # Drafts are NOT publications. The final page-generation audit sets new_articles.
        'draft_rewrites_created': len(new_articles),
        'drafted_articles': [
            {'slug': str(article.get('slug') or ''), 'source_url': str(article.get('source_url') or '')}
            for article in new_articles
        ],
        'new_articles': 0, 'live_articles': len(published), 'same_event_folds': list(SAME_EVENT_FOLDS), 'skipped': skipped, 'rewrite_skip_reasons': dict(REWRITE_SKIP_REASONS.most_common(25)), 'rewrite_skips_unattributed': max(0, skipped - sum(REWRITE_SKIP_REASONS.values())), 'rewrite_ledger_integrity': ledger_integrity, 'rewrite_ledger': {'entries': len(ledger_snapshot), 'by_outcome': dict(sorted(ledger_outcomes.items())), 'held_back_this_run': len(REWRITE_LEDGER_HELD), 'held_already_published': sum(1 for row in REWRITE_LEDGER_HELD.values() if row.get('outcome') == 'published'), 'held_rejected': sum(1 for row in REWRITE_LEDGER_HELD.values() if row.get('outcome') != 'published'), 'rejection_attempt_limit': REWRITE_REJECTION_ATTEMPT_LIMIT, 'retention_hours': REWRITE_LEDGER_RETENTION_HOURS}, 'rewrite_ledger_held_rejected': sorted((row for row in REWRITE_LEDGER_HELD.values() if row.get('outcome') != 'published'), key=lambda row: row.get('last_attempt_at') or '', reverse=True)[:60], 'published_with_style_issues': dict(STYLE_ISSUES_PUBLISHED.most_common(25)), 'local_impact': local_impact.status(), 'style_issues_block_publication': False, 'collector_counts': collector_counts, 'collector_errors': collector_errors, 'rss_feed_failures': dict(RSS_FEED_FAILURES), 'rss_feed_empty': dict(RSS_FEED_EMPTY), 'clean_ip_relay': (clean_ip_fetch.status(CLEAN_IP_CONFIG) if clean_ip_fetch is not None else {'enabled': False}), 'men_newsletter': men_newsletter_status, 'immediate_first': list(IMMEDIATE_LAST_RUN), 'source_counts': dict(sorted(source_counts.items(), key=lambda item: item[1], reverse=True)), 'selected_by_category': dict(sorted(selected_by_category.items())), 'published_by_category': dict(sorted(published_by_category.items())), 'openai_enabled': bool(api_key), 'ai_rewrite_required': AI_REWRITE_REQUIRED, 'source_led_fallback_enabled': True, 'crime_auto_publish_enabled': True, 'crime_direct_publish_enabled': True, 'crime_ai_gate_enabled': False, 'crime_review_queue_enabled': False, 'crime_anonymisation_enabled': False, 'crime_source_overlap_guard_enabled': False, 'protected_identity_filter_enabled_for_non_crime': True, 'source_overlap_guard_enabled_for_non_crime': True, 'same_day_only': SAME_DAY_ONLY, 'prohibited_sources': ['rochdaleonline.co.uk'], 'selected_story_keys': [candidate.story_key for candidate in selected_candidates], 'selected_candidate_urls': [candidate.source_url for candidate in selected_candidates], 'x_social_records': len(x_social_records), 'facebook_social_records': len(facebook_social_records), 'stories_with_social_context': sum((1 for candidate in candidates if candidate.social_context)), 'x_enabled': bool(X_BEARER_TOKEN), 'facebook_comments_enabled': bool(FACEBOOK_PAGE_ACCESS_TOKEN and FACEBOOK_COMMENTS_ENABLED), 'locality_rule': 'Single-word locality names require geographical context; person surnames are not accepted as locations.', 'story_identity_rule': 'Stories are clustered by named entities, subject terms, area, category and date; interviews/reactions are merged into the underlying announcement where they describe the same event.', 'selection_policy': 'One story is reserved for each represented category and each represented official ward before source-rotating fill selection.', 'coverage': selection_diagnostics, 'official_ward_count': len(ROCHDALE_WARDS), 'career_and_vacancy_content_banned': True, 'search_query_count': len(SEARCH_QUERY_SPECS), 'search_queries': [{'label': spec.label, 'query': spec.query, 'category': spec.category, 'ward': spec.ward, 'person': spec.person, 'location_slug': spec.location_slug, 'location_name': spec.location_name} for spec in SEARCH_QUERY_SPECS], 'search_plan_rotation': [{'label': spec.label, 'query': spec.query, 'category': spec.category, 'ward': spec.ward} for spec in (SEARCH_PLAN_ROTATION or SEARCH_QUERY_SPECS)], 'robots_policy': 'Direct fetching is never attempted when robots.txt declines it; RSS, indexed search results and authorised APIs are used instead.', 'robots_denied_count': len(ROBOTS_DENIED_URLS), 'robots_denied_urls': ROBOTS_DENIED_URLS[:100], 'slow_domain_failure_threshold': SLOW_DOMAIN_FAILURE_THRESHOLD, 'slow_domains_circuit_broken_this_run': sorted(domain for domain, count in SLOW_DOMAIN_FAILURES.items() if count >= SLOW_DOMAIN_FAILURE_THRESHOLD), 'slow_domain_failure_counts': dict(sorted(SLOW_DOMAIN_FAILURES.items(), key=lambda item: item[1], reverse=True)), 'men_rochdale_source': {'enabled': True, 'mode': 'official section RSS', 'section_url': 'https://www.manchestereveningnews.co.uk/all-about/rochdale', 'feed_url': 'https://www.manchestereveningnews.co.uk/all-about/rochdale?service=rss', 'direct_page_crawling': False}})
    log.info('Complete: %d live articles, %d new, %d AI/fallback attempts, %d skipped, %d duplicates merged', len(published), len(new_articles), ai_count, skipped, max(0, len(raw_candidates) - len(candidates)))
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
