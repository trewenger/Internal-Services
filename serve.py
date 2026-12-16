import os
os.environ['PRODUCTION'] = '1'

from waitress import serve
from app import app

if __name__ == '__main__':
    # 16 worker threads (waitress default is 4). Routing portal kiosks refresh every 30 s and each refresh
    # waits ~0.7 s on Intuiflow (plus a 2–5 s work-order detail lookup per order per minute); with ~50
    # kiosks the default 4 threads would be mostly busy waiting, slowing every page in the app.
    serve(app, host='127.0.0.1', port=5000, threads=16)
