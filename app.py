import sqlite3, json, csv, io, os, secrets, hmac, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
DB=Path(__file__).with_name('assetflow.db')
SESSIONS={}
PASSWORD=os.environ.get('ASSETFLOW_PASSWORD','demo1234')
VIEW_PASSWORD=os.environ.get('ASSETFLOW_VIEW_PASSWORD','viewer1234')
def connect():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c
def init():
 with connect() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY,name TEXT NOT NULL,department TEXT NOT NULL); CREATE TABLE IF NOT EXISTS assets(id INTEGER PRIMARY KEY,name TEXT NOT NULL,serial TEXT UNIQUE NOT NULL,category TEXT NOT NULL,stock INTEGER NOT NULL CHECK(stock>=0),owner INTEGER REFERENCES people(id)); CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY,asset INTEGER REFERENCES assets(id),issue TEXT NOT NULL,status TEXT NOT NULL); CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY,action TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);''')
  c.execute("CREATE TABLE IF NOT EXISTS assignments(id INTEGER PRIMARY KEY, asset INTEGER NOT NULL, person INTEGER NOT NULL, asset_name TEXT NOT NULL, person_name TEXT NOT NULL, started TEXT DEFAULT CURRENT_TIMESTAMP, ended TEXT)")
  for table,col,definition in [('assets','location',"TEXT DEFAULT ''"),('assets','notes',"TEXT DEFAULT ''"),('assets','minimum','INTEGER DEFAULT 2'),('tickets','priority',"TEXT DEFAULT 'Normal'"),('tickets','created',"TEXT DEFAULT ''"),('people','email',"TEXT DEFAULT ''")]:
   if col not in [r[1] for r in c.execute('PRAGMA table_info('+table+')')]: c.execute('ALTER TABLE '+table+' ADD COLUMN '+col+' '+definition)
  if not c.execute('SELECT 1 FROM history').fetchone():
   c.execute("INSERT INTO people(id,name,department) VALUES(1,'Deniz Yılmaz','IT'),(2,'Ece Kaya','Operasyon')")
   c.execute("INSERT INTO assets(id,name,serial,category,stock,owner) VALUES(1,'ThinkPad T14','DEMO-001','Bilgisayar',1,1),(2,'Dell P2422H','DEMO-002','Monitör',8,NULL),(3,'iPhone 13','DEMO-003','Telefon',2,NULL)")
   c.execute("INSERT INTO tickets(id,asset,issue,status) VALUES(1,3,'Ekran kontrolü','Açık')")
   c.execute("INSERT INTO history(action) VALUES('Örnek veriler oluşturuldu')")
  c.execute("INSERT INTO assignments(asset,person,asset_name,person_name) SELECT a.id,p.id,a.name,p.name FROM assets a JOIN people p ON p.id=a.owner WHERE NOT EXISTS(SELECT 1 FROM assignments x WHERE x.asset=a.id AND x.ended IS NULL)")
EXTRA = {'vendors':['name','contact','email','phone'], 'licenses':['name','vendor','seats','used','expires','cost'], 'maintenance':['asset','task','due','status'], 'purchases':['name','vendor','quantity','cost','status','date']}
def upgrade():
 with connect() as c:
  c.executescript("""CREATE TABLE IF NOT EXISTS vendors(id INTEGER PRIMARY KEY,name TEXT NOT NULL,contact TEXT,email TEXT,phone TEXT); CREATE TABLE IF NOT EXISTS licenses(id INTEGER PRIMARY KEY,name TEXT NOT NULL,vendor TEXT,seats INTEGER,used INTEGER,expires TEXT,cost REAL); CREATE TABLE IF NOT EXISTS maintenance(id INTEGER PRIMARY KEY,asset INTEGER REFERENCES assets(id),task TEXT,due TEXT,status TEXT); CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY,name TEXT,vendor TEXT,quantity INTEGER,cost REAL,status TEXT,date TEXT);""")
  for t,k,d in [('assets','state',"TEXT DEFAULT 'Aktif'"),('assets','cost','REAL DEFAULT 0'),('assets','warranty',"TEXT DEFAULT ''"),('tickets','assignee',"TEXT DEFAULT ''"),('tickets','due',"TEXT DEFAULT ''")]:
   if k not in [r[1] for r in c.execute('PRAGMA table_info('+t+')')]: c.execute('ALTER TABLE '+t+' ADD COLUMN '+k+' '+d)
def extra_mutate(d):
 t=d['table']; fields=EXTRA[t]; op=d['op']; vals=[]
 for k in (fields if op!='delete' else []):
  v=d.get(k,'')
  if k in ('seats','used','quantity','asset'): v=int(v); assert v>=0
  elif k=='cost': v=float(v); assert 0<=v<1e12
  else: v=str(v).strip()[:1000]
  vals.append(v)
 if t=='licenses' and op!='delete' and vals[3]>vals[2]: raise ValueError('Koltuk sayısı')
 with connect() as c:
  if op=='delete': c.execute('DELETE FROM '+t+' WHERE id=?',(int(d['id']),))
  elif op=='add': c.execute('INSERT INTO '+t+'('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',vals)
  elif op=='edit': c.execute('UPDATE '+t+' SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',vals+[int(d['id'])])
  else: raise ValueError('İşlem')
  c.execute('INSERT INTO history(action) VALUES(?)',(t+': '+op,))
def snapshot():
 with connect() as c: return {t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY id DESC')] for t in ('assets','people','tickets','history','assignments',*EXTRA)}
def mutate(d):
 t=d['table'];
 if t in EXTRA: return extra_mutate(d)
 op=d['op']; fields={'assets':['name','serial','category','stock','owner','location','notes','minimum','state','cost','warranty'],'people':['name','department','email'],'tickets':['asset','issue','status','priority','assignee','due']}[t]
 with connect() as c:
  old=c.execute('SELECT * FROM assets WHERE id=?',(d.get('id'),)).fetchone() if t=='assets' else None
  if op=='delete': c.execute('DELETE FROM '+t+' WHERE id=?',(int(d['id']),))
  elif op in ('add','edit'):
   v=[d.get(k) for k in fields]
   for i,k in enumerate(fields):
    if k in ('stock','asset','owner','minimum'): v[i]=int(v[i]) if v[i] not in ('',None) else None
    elif k=='cost':
     v[i]=float(v[i] or 0)
     if not 0<=v[i]<1e12: raise ValueError('Maliyet')
    else:
     v[i]=str(v[i] or '').strip()
     if not v[i] and k not in ('location','notes','email','warranty','assignee','due','state'): raise ValueError('Boş alan')
   if t=='assets' and (v[3] is None or v[3]<0 or v[7] is None or v[7]<0): raise ValueError('Stok')
   if t=='tickets' and v[3] not in ('Normal','Yüksek','Kritik'): raise ValueError('Öncelik')
   if t=='tickets' and v[2] not in ('Açık','İnceleniyor','Tamamlandı'): raise ValueError('Durum')
   if op=='add': cur=c.execute('INSERT INTO '+t+'('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',v)
   else: c.execute('UPDATE '+t+' SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',v+[int(d['id'])])
  else: raise ValueError('İşlem')
  if t=='assets':
   aid=cur.lastrowid if op=='add' else int(d['id'])
   new=c.execute('SELECT * FROM assets WHERE id=?',(aid,)).fetchone()
   if (old['owner'] if old else None)!=(new['owner'] if new else None):
    c.execute('UPDATE assignments SET ended=CURRENT_TIMESTAMP WHERE asset=? AND ended IS NULL',(aid,))
    if new and new['owner']:
     person=c.execute('SELECT name FROM people WHERE id=?',(new['owner'],)).fetchone()
     c.execute('INSERT INTO assignments(asset,person,asset_name,person_name) VALUES(?,?,?,?)',(aid,new['owner'],new['name'],person['name']))
  if t=='tickets' and op=='add': c.execute('UPDATE tickets SET created=CURRENT_TIMESTAMP WHERE id=?',(cur.lastrowid,))
  c.execute('INSERT INTO history(action) VALUES(?)',(f'{t}: {op} #{d.get("id", "yeni")}',))
class Handler(BaseHTTPRequestHandler):
 def send(self,body,status=200,kind='application/json',headers=None):
  if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False).encode()
  self.send_response(status); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff')
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(body)
 def token(self): return self.headers.get('Cookie','').partition('session=')[2].split(';')[0]
 def do_GET(self):
  p=urlparse(self.path).path
  if p=='/': return self.send(Path(__file__).with_name('index.html').read_bytes(),kind='text/html; charset=utf-8')
  if self.token() not in SESSIONS: return self.send({'error':'Giriş gerekli'},401)
  if p=='/api/data': return self.send({**snapshot(),'role':SESSIONS[self.token()]})
  if p=='/backup':
   if SESSIONS[self.token()]!='admin': return self.send({},403)
   import tempfile
   with tempfile.TemporaryDirectory() as tmp:
    target=Path(tmp)/'backup.db'
    with connect() as source, sqlite3.connect(target) as dest: source.backup(dest)
    dest.close(); return self.send(target.read_bytes(),kind='application/octet-stream',headers={'Content-Disposition':'attachment; filename=assetflow-backup.db'})
  if p=='/export':
   out=io.StringIO(); w=csv.writer(out,delimiter=';'); w.writerow(['ID','Cihaz','Seri','Kategori','Stok','Personel ID','Konum','Not','Minimum'])
   for r in snapshot()['assets']: w.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v for v in list(r.values())[:9]])
   return self.send(('\ufeff'+out.getvalue()).encode(),kind='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename=envanter.csv'})
  self.send({},404)
 def do_POST(self):
  try:
   if self.headers.get('Content-Type')!='application/json': return self.send({},415)
   n=int(self.headers.get('Content-Length',0));
   if n>100000: return self.send({},413)
   d=json.loads(self.rfile.read(n)); p=self.path
   if p=='/login':
    if d.get('user') not in ('admin','viewer') or not hmac.compare_digest(str(d.get('password','')),PASSWORD if d.get('user')=='admin' else VIEW_PASSWORD): return self.send({'error':'Hatalı giriş'},401)
    token=secrets.token_urlsafe(32); SESSIONS[token]=d['user']; return self.send({'ok':True},headers={'Set-Cookie':f'session={token}; HttpOnly; SameSite=Strict; Path=/'})
   if self.token() not in SESSIONS: return self.send({},401)
   if p=='/logout': SESSIONS.pop(self.token(),None); return self.send({'ok':True},headers={'Set-Cookie':'session=; Max-Age=0; Path=/'})
   if p!='/api/mutate': return self.send({},404)
   if SESSIONS[self.token()]!='admin': return self.send({'error':'Salt okunur hesap'},403)
   mutate(d); self.send({'ok':True})
  except (ValueError,KeyError,TypeError,AssertionError,sqlite3.Error): self.send({'error':'Geçersiz veya ilişkili kayıt. Alanları kontrol edin.'},400)
if __name__=='__main__':
 init(); upgrade(); port=int(os.environ.get('ASSETFLOW_PORT','5000')); print(f'AssetFlow: http://127.0.0.1:{port}');
 try: ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()
 except KeyboardInterrupt: print('AssetFlow stopped.')
