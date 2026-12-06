"""Sync every connected eBay store and re-import cost sheets once, then exit.
Used by a cron job where the app can't run its own background loop (cPanel/Passenger).
Run:  python sync_cli.py
"""
import passenger_wsgi  # noqa: F401  (loads .env the same way the site does)
import app

if __name__ == '__main__':
    app.sync_all()
    print('sync finished')
