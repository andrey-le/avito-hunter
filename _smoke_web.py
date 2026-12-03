from pathlib import Path

from fastapi.testclient import TestClient

import web_app

DB_PATH = Path(__file__).resolve().parent / "avito_hunter.db"
app = web_app.create_app(DB_PATH)
client = TestClient(app)
for path in ['/','/searches','/listings','/scheduler','/history','/settings','/listings/8338408929']:
    r=client.get(path)
    print(path, r.status_code, len(r.text))
for path in ['/api/stats','/api/searches','/api/listings?page_size=2','/api/scans?page_size=2','/api/scheduler/status','/api/settings/telegram']:
    r=client.get(path)
    print(path, r.status_code, str(r.json())[:200])
