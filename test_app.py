import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import app


class Unit(unittest.TestCase):
    def setUp(self):
        self.query = app.params('00059', date.today())
        self.offer = {'vacant': {'generalVacantRoom': 1, 'membershipVacantRoom': 9}}
        self.plan = dict(hotelCode='00059', canReservation=True, roomTypeList=[{'plans':[self.offer]}])
        self.data = {'query':self.query.copy(),'props':{'pageProps':{'planResponse':self.plan}}}

    def test_available(self):
        self.assertTrue(app.parse(self.data,self.query))

    def test_members_only(self):
        self.offer['vacant']['generalVacantRoom'] = 0
        self.assertFalse(app.parse(self.data,self.query))

    def test_wrong_date(self):
        self.data['query']['start']='other'
        with self.assertRaises(ValueError): app.parse(self.data,self.query)

    def test_changed_schema(self):
        del self.offer['vacant']
        with self.assertRaises(KeyError): app.parse(self.data,self.query)
        with self.assertRaises(ValueError): app.payload('<html/>')

    def test_inclusive_dates(self):
        d = date.today()
        self.assertEqual(list(app.dates(str(d),str(d+timedelta(days=1)))),[d,d+timedelta(days=1)])
        with self.assertRaises(ValueError): list(app.dates(str(d+timedelta(days=1)),str(d)))


class LocalServer(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old=app.DB
        self.addCleanup(setattr,app,'DB',old)
        app.DB=Path(folder.name)/'test.db'
        app.initialize()
        server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url=f'http://127.0.0.1:{server.server_port}'
        self.day=date.today()
        self.wish=dict(hotel='00059',first=str(self.day),last=str(self.day+timedelta(days=1)))

    def post(self,path,data):
        with urlopen(Request(self.url+path,json.dumps(data).encode(),headers={'Origin':self.url,'Content-Type':'application/json'})) as r:
            return json.load(r)

    def state(self):
        with urlopen(self.url+'/state') as r: return json.load(r)

    def test_smoke(self):
        with urlopen(self.url) as r: self.assertIn('東横INN',r.read().decode())
        self.assertTrue(self.post('/add',self.wish)['ok'])
        self.assertTrue(self.post('/check',{})['ok'])
        self.assertEqual(len(self.state()['wishes']),1)
        self.post('/remove',{'id':1})
        self.assertFalse(self.state()['wishes'])

    def test_invalid_and_duplicate(self):
        self.post('/add',self.wish)
        for change in ({},{'last':'2000-01-01'},{'hotel':'xxxxx'}):
            with self.assertRaises(HTTPError) as err: self.post('/add',self.wish|change)
            self.assertEqual(err.exception.code,400)

    def test_sanity_availability_transitions(self):
        def one_available(code,day): return day>self.day
        def offline(code,day): raise TimeoutError()
        app.scan(delay=0,fetch=lambda *_:False)
        self.post('/add',self.wish)
        for fetch in (one_available,offline,one_available):
            app.scan(fetch,0)
            if fetch==offline: self.assertEqual(self.state()['wishes'][0]['nights'][0]['state'],'查詢失敗')
        state=self.state()
        self.assertEqual(len(state['alerts']),1)
        self.assertEqual([n['state'] for n in state['wishes'][0]['nights']],['無可訂房','有空房'])
        app.scan(lambda *_:False,0)
        app.scan(one_available,0)
        self.assertEqual(len(self.state()['alerts']),2)


if __name__=='__main__':
    unittest.main(verbosity=2)
