import base64, io, os, json, smtplib, threading, time, hmac
from email.message import EmailMessage
from datetime import date
from pathlib import Path
import openpyxl, qrcode
import app as a

def init():
 a.init(); a.upgrade()
 with a.connect() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS budgets(id INTEGER PRIMARY KEY,department TEXT UNIQUE,amount REAL NOT NULL); CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY,asset INTEGER REFERENCES assets(id),name TEXT,content BLOB); CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,message TEXT UNIQUE,sent INTEGER DEFAULT 0);''')
  if 'closed' not in [r[1] for r in c.execute('pragma table_info(tickets)')]: c.execute('ALTER TABLE tickets ADD COLUMN closed TEXT')
  c.executescript("CREATE TRIGGER IF NOT EXISTS ticket_close AFTER UPDATE OF status ON tickets BEGIN UPDATE tickets SET closed=CASE WHEN NEW.status='Tamamlandı' THEN COALESCE(OLD.closed,CURRENT_TIMESTAMP) ELSE NULL END WHERE id=NEW.id; END;")

def notify():
 with a.connect() as c:
  for t in c.execute("SELECT * FROM tickets WHERE due<>'' AND due<date('now') AND status<>'Tamamlandı'"):
   c.execute('INSERT OR IGNORE INTO notifications(message) VALUES(?)',(f'SLA overdue: #{t["id"]} {t["issue"]}',))
  if not os.getenv('SMTP_HOST') or not os.getenv('SMTP_TO'): return
  for r in c.execute('SELECT * FROM notifications WHERE sent=0').fetchall():
   m=EmailMessage(); m['From']=os.getenv('SMTP_FROM',os.getenv('SMTP_USER','assetflow@localhost')); m['To']=os.environ['SMTP_TO']; m['Subject']='AssetFlow SLA'; m.set_content(r['message'])
   with smtplib.SMTP(os.environ['SMTP_HOST'],int(os.getenv('SMTP_PORT','587')),timeout=10) as s:
    s.starttls();
    if os.getenv('SMTP_USER'): s.login(os.environ['SMTP_USER'],os.environ['SMTP_PASSWORD'])
    s.send_message(m)
   c.execute('UPDATE notifications SET sent=1 WHERE id=?',(r['id'],)); c.commit()

def worker():
 while True:
  try: notify()
  except Exception as e: print('Notification error:',type(e).__name__)
  time.sleep(60)

class Handler(a.Handler):
 def role(self): return a.SESSIONS.get(self.token())
 def do_GET(self):
  p=self.path.split('?')[0]; parts=p.split('/')
  if p=='/enterprise.js': return self.send(Path(__file__).with_name('enterprise.js').read_bytes(),kind='application/javascript')
  if p=='/api/docs': return self.send(Path(__file__).with_name('openapi.json').read_bytes())
  if not self.role(): return super().do_GET()
  if p=='/api/enterprise':
   with a.connect() as c: return self.send({t:[dict(r) for r in c.execute(q)] for t,q in {'budgets':'SELECT * FROM budgets','documents':'SELECT id,asset,name FROM documents','notifications':'SELECT * FROM notifications','tickets':'SELECT * FROM tickets'}.items()})
  if p=='/template.xlsx':
   w=openpyxl.Workbook(); w.active.append(['name','serial','category','stock','location','cost']); w.active.append(['Laptop','EXAMPLE-001','Bilgisayar',1,'IT',10000]); b=io.BytesIO(); w.save(b); return self.send(b.getvalue(),kind='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename=template.xlsx'})
  if len(parts)==3 and parts[1] in ('qr','document'):
   try:
    with a.connect() as c:
     if parts[1]=='qr':
      r=c.execute('SELECT serial,name FROM assets WHERE id=?',(int(parts[2]),)).fetchone(); b=io.BytesIO(); qrcode.make(f'AssetFlow | {r["serial"]} | {r["name"]}').save(b,format='PNG'); return self.send(b.getvalue(),kind='image/png')
     r=c.execute('SELECT content FROM documents WHERE id=?',(int(parts[2]),)).fetchone(); return self.send(r['content'],kind='application/octet-stream',headers={'Content-Disposition':'attachment; filename=document.bin'})
   except (ValueError,TypeError): return self.send({},404)
  return super().do_GET()
 def do_POST(self):
  p=self.path
  if p not in ('/api/enterprise','/login','/api/mutate'): return super().do_POST()
  try:
   n=int(self.headers.get('Content-Length',0)); assert 0<n<=8000000 and self.headers.get('Content-Type')=='application/json'; d=json.loads(self.rfile.read(n))
   if p=='/login':
    users={'admin':a.PASSWORD,'viewer':a.VIEW_PASSWORD,'technician':os.getenv('ASSETFLOW_TECH_PASSWORD','tech1234'),'finance':os.getenv('ASSETFLOW_FINANCE_PASSWORD','finance1234')}; u=d.get('user'); assert u in users and hmac.compare_digest(str(d.get('password','')),users[u]); token=a.secrets.token_urlsafe(32); a.SESSIONS[token]=u; return self.send({'ok':True},headers={'Set-Cookie':f'session={token}; HttpOnly; SameSite=Strict; Path=/'})
   role=self.role();
   if not role: return self.send({},401)
   if p=='/api/mutate':
    if not (role=='admin' or role=='technician' and d['table'] in ('tickets','maintenance') or role=='finance' and d['table'] in ('purchases','licenses','vendors')): return self.send({},403)
    a.mutate(d); return self.send({'ok':True})
   op=d['op']; allowed={'admin':{'import','upload','budget','move'},'technician':{'move','upload'},'finance':{'budget'}}
   if op not in allowed.get(role,set()): return self.send({},403)
   with a.connect() as c:
    if op=='budget':
     amount=float(d['amount']); assert 0<=amount<1e12; c.execute('INSERT INTO budgets(department,amount) VALUES(?,?) ON CONFLICT(department) DO UPDATE SET amount=excluded.amount',(str(d['department'])[:100],amount))
    elif op=='move':
     assert d['status'] in ('Açık','İnceleniyor','Tamamlandı'); c.execute('UPDATE tickets SET status=? WHERE id=?',(d['status'],int(d['id'])))
    elif op=='upload':
     b=base64.b64decode(d['content'],validate=True); assert len(b)<=5000000; name=Path(d['name']).name; assert Path(name).suffix.lower() in ('.pdf','.png','.jpg','.jpeg','.txt'); c.execute('INSERT INTO documents(asset,name,content) VALUES(?,?,?)',(int(d['asset']),name,b))
    elif op=='import':
     import zipfile
     b=base64.b64decode(d['content'],validate=True); z=zipfile.ZipFile(io.BytesIO(b)); assert sum(x.file_size for x in z.infolist())<30000000; w=openpyxl.load_workbook(io.BytesIO(b),read_only=True,data_only=True); rows=w.active.values; assert list(next(rows))==['name','serial','category','stock','location','cost']; count=0
     for name,serial,category,stock,location,cost in rows:
      if not name: continue
      count+=1; assert count<=5000 and serial and category and int(stock)>=0 and 0<=float(cost or 0)<1e12; c.execute('INSERT INTO assets(name,serial,category,stock,location,cost) VALUES(?,?,?,?,?,?)',(str(name),str(serial),str(category),int(stock),str(location or ''),float(cost or 0)))
    c.execute('INSERT INTO history(action) VALUES(?)',(f'{role}: {op}',))
   return self.send({'ok':True})
  except Exception: return self.send({'error':'Invalid request / Geçersiz işlem'},400)

if __name__=='__main__':
 init(); threading.Thread(target=worker,daemon=True).start(); port=int(os.getenv('ASSETFLOW_PORT','5000')); print(f'AssetFlow 5: http://127.0.0.1:{port}'); a.ThreadingHTTPServer((os.getenv('ASSETFLOW_HOST','127.0.0.1'),port),Handler).serve_forever()
