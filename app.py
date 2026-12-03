import json
import os
import re
import sqlite3
import sys
import threading
import time
import webbrowser
from contextlib import closing
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'wishlist.sqlite3'
if getattr(sys, 'frozen', False):
    DB = Path(os.environ['LOCALAPPDATA']) / 'ToyokoInnHunter' / 'wishlist.sqlite3'
BASE = 'https://www.toyoko-inn.com/china/'
INTERVAL = 900
wake = threading.Event()
running = threading.Lock()
next_run = 0.0


def payload(html):
    match = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        raise ValueError('官網頁面格式已改變')
    return json.loads(match[1])


def catalog(node):
    found = {}
    if isinstance(node, dict):
        if re.fullmatch(r'[0-9]{5}', str(node.get('hotelCode'))) and node.get('name') and 'hotelStatus' in node:
            found[node['hotelCode']] = node['name']
        node = node.values()
    elif not isinstance(node, list):
        return found
    for child in node:
        found.update(catalog(child))
    return found


def params(code, day):
    return dict(hotel=code, people='1', room='1', smoking='all', start=str(day), end=str(day + timedelta(days=1)))


def booking(query):
    return BASE + 'search/result/room_plan/?' + urlencode(query)


def parse(data, query):
    if any(data['query'].get(k) != v for k, v in query.items()):
        raise ValueError('官網回傳的條件不符')
    plan = data['props']['pageProps']['planResponse']
    if plan['hotelCode'] != query['hotel'] or type(plan['canReservation']) is not bool:
        raise ValueError('分店或預訂狀態不明')
    if not plan['canReservation']:
        return False
    rooms = plan['roomTypeList']
    if not isinstance(rooms, list):
        raise ValueError('缺少房型資料')
    counts = []
    for room in rooms:
        if not isinstance(room['plans'], list):
            raise ValueError('缺少方案資料')
        for offer in room['plans']:
            n = offer['vacant']['generalVacantRoom']
            if type(n) is not int or n < 0:
                raise ValueError('剩餘房數不明')
            counts.append(n)
    return any(counts)


def check(code, day):
    query = params(code, day)
    with urlopen(Request(booking(query), headers={'User-Agent': 'LocalVacancyNotebook/1.0'}), timeout=18) as r:
        return parse(payload(r.read().decode()), query)


def initialize():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB)) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS wishes(id INTEGER PRIMARY KEY AUTOINCREMENT, hotel TEXT, first TEXT, last TEXT, UNIQUE(hotel, first, last));
        CREATE TABLE IF NOT EXISTS nights(wish INTEGER, day TEXT, state TEXT, previous INTEGER, checked INTEGER, PRIMARY KEY(wish,day));
        CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, hotel TEXT, day TEXT, stamp INTEGER);
        """)


def dates(first, last):
    a, b = date.fromisoformat(first), date.fromisoformat(last)
    if a > b:
        raise ValueError('最後入住日須等於或晚於第一個入住日')
    a = max(a, date.today())
    while a <= b:
        yield a
        a += timedelta(days=1)


def scan(fetch=check, delay=0.6):
    cache = {}
    with closing(sqlite3.connect(DB)) as db, db:
        for wid, code, first, last in db.execute('SELECT * FROM wishes').fetchall():
            for day in dates(first, last):
                if not db.execute('SELECT 1 FROM wishes WHERE id=?', (wid,)).fetchone():
                    break
                key = code, day
                if key not in cache:
                    try:
                        cache[key] = fetch(*key)
                    except Exception as exc:
                        print('查詢失敗', code, day, repr(exc), flush=True)
                        cache[key] = None
                    time.sleep(delay)
                value = cache[key]
                with db:
                    if not db.execute('SELECT 1 FROM wishes WHERE id=?', (wid,)).fetchone():
                        break
                    row = db.execute('SELECT previous FROM nights WHERE wish=? AND day=?', (wid,str(day))).fetchone()
                    previous = row[0] if row else None
                    if value and not previous:
                        db.execute('INSERT INTO alerts(hotel,day,stamp) VALUES(?,?,?)',(code,str(day),int(time.time())))
                    state = {True:'有空房',False:'無可訂房',None:'查詢失敗'}[value]
                    db.execute('INSERT OR REPLACE INTO nights VALUES(?,?,?,?,?)',(wid,str(day),state,previous if value is None else value,int(time.time())))


def scheduler():
    global next_run
    while True:
        wake.clear()
        next_run = time.time() + INTERVAL
        with running:
            try:
                scan()
            except Exception as exc:
                print('掃描中斷',repr(exc),flush=True)
        wake.wait(max(0, next_run-time.time()))


HOTELS = json.loads((ROOT/'hotels.json').read_text(encoding='utf-8-sig'))


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, status=200, mime='application/json'):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime+'; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def do_GET(self):
        if not self.local():
            return self.reply({},403)
        if self.path == '/':
            return self.reply((ROOT/'index.html').read_bytes(),mime='text/html')
        if self.path == '/hotels':
            return self.reply(HOTELS)
        if self.path != '/state':
            return self.reply({},404)
        with closing(sqlite3.connect(DB)) as db, db:
            db.row_factory = sqlite3.Row
            wishes = [dict(r) for r in db.execute('SELECT * FROM wishes ORDER BY id DESC')]
            for w in wishes:
                w['nights'] = [dict(r) for r in db.execute('SELECT * FROM nights WHERE wish=? AND day>=? ORDER BY day',(w['id'],str(date.today())))]
            alerts = [dict(r) for r in db.execute('SELECT * FROM alerts ORDER BY id DESC LIMIT 100')]
        self.reply(dict(wishes=wishes, alerts=alerts, busy=running.locked(), next=next_run))

    def do_POST(self):
        if not self.local() or self.headers.get('Origin') != 'http://'+self.headers['Host'] or self.headers.get('Content-Type') != 'application/json':
            return self.reply({},403)
        try:
            length = int(self.headers.get('Content-Length',0))
            if not 0 < length <= 4096:
                raise ValueError('請求長度不符')
            obj = json.loads(self.rfile.read(length))
            with closing(sqlite3.connect(DB)) as db, db:
                if self.path == '/add':
                    code, first, last = (obj[k] for k in ('hotel','first','last'))
                    if code not in HOTELS or first < str(date.today()) or any(not re.fullmatch(r'\d{4}-\d\d-\d\d', d) for d in (first,last)):
                        raise ValueError('請選擇分店及今天以後的入住日')
                    next(dates(first,last))
                    db.execute('INSERT INTO wishes(hotel,first,last) VALUES(?,?,?)',(code,first,last))
                elif self.path == '/remove':
                    db.execute('DELETE FROM wishes WHERE id=?',(obj['id'],))
                    db.execute('DELETE FROM nights WHERE wish=?',(obj['id'],))
                elif self.path != '/check':
                    return self.reply({},404)
            if self.path == '/add' or (self.path == '/check' and not running.locked()):
                wake.set()
            self.reply({'ok':True})
        except (KeyError,ValueError,TypeError,sqlite3.IntegrityError) as exc:
            self.reply({'error':'這筆願望已存在' if isinstance(exc,sqlite3.IntegrityError) else str(exc)},400)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Toyoko Inn room availability tracker')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    initialize()
    threading.Thread(target=scheduler,daemon=True).start()
    address = f'http://127.0.0.1:{server.server_port}'
    print(address, flush=True)
    if not args.no_browser:
        webbrowser.open(address)
    server.serve_forever()
