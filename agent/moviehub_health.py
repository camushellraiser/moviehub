"""Observe the configured local translator without sending any subtitle text."""
import logging
import time
from datetime import datetime, timezone
import keyring
import requests

_last=0.0

def translator_state():
    token=keyring.get_password('MovieHub Agent AL','translator_token')
    if not token:return 'unconfigured'
    try:
        with requests.Session() as s:
            s.trust_env=False
            # The existing authenticated server intentionally rejects an empty
            # batch with HTTP 400, before model inference.
            r=s.post('http://192.168.1.107:8765/translate',headers={'Authorization':'Bearer '+token},
                     json={'lines':[]},timeout=4,allow_redirects=False)
            if r.status_code in (401,403):return 'auth_error'
            if r.status_code==400 and r.json()=={}:return 'online'
            return 'offline'
    except (requests.RequestException,ValueError):
        return 'offline'

def publish_translator(session,url,key,token,device):
    global _last
    now=time.monotonic()
    if _last and now-_last<60:return
    _last=now
    try:
        state=translator_state()
        r=session.patch(url+'/rest/v1/moviehub_devices',params={'id':'eq.'+device},
            headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'return=minimal'},
            json={'translator_status':state,'translator_checked_at':datetime.now(timezone.utc).isoformat()},timeout=10)
        if r.status_code not in (400,401,403,404):r.raise_for_status()
    except Exception as exc:
        logging.warning('Translator health unavailable: %s',type(exc).__name__)
