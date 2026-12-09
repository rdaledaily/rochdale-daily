"""The rd-relay route: only listed hosts, only when configured, original URL kept.

Run: PYTHONPATH=scraper python scraper/test_clean_ip_fetch.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from requests.models import Response

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_ip_fetch as cif  # noqa: E402

FAILURES = []


def check(condition, label):
    print(('PASS ' if condition else 'FAIL ') + label)
    if not condition:
        FAILURES.append(label)


sent = []


def fake_send(self, request, **kwargs):
    sent.append(request.url)
    response = Response()
    response.status_code = 200
    response._content = b'<rss><channel><item><title>A</title></item></channel></rss>'
    response.headers['content-type'] = 'application/rss+xml'
    if '/fetch?url=' in request.url:
        response.headers['x-relay-final-url'] = 'https://www.gmp.police.uk/news/greater-manchester/news/GetNewsRss/'
    response.url = request.url
    response.request = request
    return response


HTTPAdapter.send = fake_send  # every adapter, relay included, ends here

with tempfile.TemporaryDirectory() as tmp:
    cfg_path = Path(tmp) / 'feed_proxy.json'
    cfg_path.write_text(json.dumps({'base_url': '', 'hosts': ['www.gmp.police.uk']}))
    off = cif.load_config(cfg_path)
    session = requests.Session()
    cif.install(session, off)
    session.get('https://www.gmp.police.uk/news/greater-manchester/news/GetNewsRss/')
    check(sent[-1].startswith('https://www.gmp.police.uk/'), 'with no base_url nothing is relayed')
    check(cif.status(off)['enabled'] is False, 'status reports the relay off')

    cfg_path.write_text(json.dumps({'base_url': 'http://insecure.example', 'hosts': ['www.gmp.police.uk']}))
    check(cif.load_config(cfg_path)['base_url'] == '', 'a non-https relay address is ignored')

    cfg_path.write_text(json.dumps({'base_url': 'https://rd-relay.example.workers.dev/', 'hosts': ['WWW.GMP.POLICE.UK']}))
    on = cif.load_config(cfg_path)
    session = requests.Session()
    cif.install(session, on)
    response = session.get('https://www.gmp.police.uk/news/greater-manchester/news/GetNewsRss/')
    check(sent[-1].startswith('https://rd-relay.example.workers.dev/fetch?url=https%3A%2F%2Fwww.gmp.police.uk%2F'),
          'a listed host goes to the relay with the page URL encoded')
    check(response.url == 'https://www.gmp.police.uk/news/greater-manchester/news/GetNewsRss/',
          'the response carries the site\'s own URL, not the relay\'s')
    session.get('https://www.bbc.co.uk/news/england/manchester')
    check(sent[-1].startswith('https://www.bbc.co.uk/'), 'an unlisted host is never relayed')
    session.get('https://www.gmp.police.uk.evil.example/x')
    check(sent[-1].startswith('https://www.gmp.police.uk.evil.example/'), 'look-alike hosts are not relayed')
    check(any('HTTP 200' in key for key in cif.status(on)['responses']), 'relayed responses are counted for the run status')

    # 30 Nov 2026: the address comes from the RD_RELAY_BASE_URL secret so the
    # Cloudflare account name never appears in the public repo.
    cfg_path.write_text(json.dumps({'base_url': '', 'hosts': ['www.gmp.police.uk']}))
    os.environ['RD_RELAY_BASE_URL'] = 'https://rd-relay.secret.workers.dev/'
    check(cif.load_config(cfg_path)['base_url'] == 'https://rd-relay.secret.workers.dev', 'the secret switches the relay on')
    os.environ['RD_RELAY_BASE_URL'] = 'http://insecure.example'
    check(cif.load_config(cfg_path)['base_url'] == '', 'a non-https secret is ignored')
    del os.environ['RD_RELAY_BASE_URL']

raw_repo_cfg = json.loads((Path(__file__).resolve().parent / 'feed_proxy.json').read_text())
# A workers.dev address carries the Cloudflare account name, which must never
# be published (the editor works anonymously). Since 9 Dec 2026 the relay runs
# on the paper's own domain, which names no account, so only that is allowed.
from urllib.parse import urlparse
committed = str(raw_repo_cfg.get('base_url') or '')
committed_host = urlparse(committed).hostname or ''
check(not committed or (committed.startswith('https://') and committed_host.endswith('.rochdaledaily.co.uk')),
      'a committed relay address is on rochdaledaily.co.uk, never workers.dev or another account-named host')
repo_cfg = cif.load_config()
check('www.rochdaletimes.co.uk' in repo_cfg['hosts'], 'the Rochdale Times feed is on the relay list')
# Editor, 17 Nov 2026: the MEN's borough feeds go through the relay.
check('www.manchestereveningnews.co.uk' in repo_cfg['hosts'], 'the MEN is on the relay list')

worker = (Path(__file__).resolve().parents[1] / 'workers' / 'rd-relay' / 'worker.js').read_text()
for host in repo_cfg['hosts']:
    check(f'"{host}"' in worker, f'worker allows {host} (config and worker agree)')

print()
if FAILURES:
    print(f'{len(FAILURES)} FAILED')
    sys.exit(1)
print('all relay checks passed')
