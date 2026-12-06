"""Entry point for cPanel "Setup Python App" (Phusion Passenger), e.g. Namecheap shared hosting.

Settings come from a .env file next to this one (same format as local), so secrets
never need to be typed into cPanel. Background sync doesn't run under Passenger;
a cPanel cron job runs sync_cli.py instead.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def load_env(path):
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(os.path.join(HERE, '.env'))
# The hosted site is https-only, whatever a copied local .env says.
os.environ['COOKIE_SECURE'] = '1'
# A relative database path would depend on Passenger's working directory; anchor it to the app folder.
db = os.environ.get('DATABASE_PATH', 'dashboard.sqlite3')
os.environ['DATABASE_PATH'] = db if os.path.isabs(db) else os.path.join(HERE, db)

from app import app as application  # noqa: E402
