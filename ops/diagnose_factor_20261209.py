"""Read-only, fixed-date provider evidence; never opens or mutates Dolt."""
import hashlib,json,os,time,urllib.request
from pathlib import Path
out=Path('factor-diagnostics');out.mkdir()
for api,day in [('adj_factor','20261120'),('adj_factor','20261111'),('adj_factor','20261207'),('adj_factor','20261208'),('adj_factor','20261209'),('daily','20261208'),('daily','20261209')]:
 fields='ts_code,trade_date,adj_factor' if api=='adj_factor' else 'ts_code,trade_date,open,high,low,close,vol,amount'
 body=json.dumps({'api_name':api,'token':os.environ['TUSHARE'],'params':{'trade_date':day},'fields':fields}).encode()
 request=urllib.request.Request('https://api.tushare.pro',data=body,headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(request,timeout=60) as response:payload=response.read()
 result=json.loads(payload)
 if result.get('code')!=0:raise RuntimeError('Provider request failed: '+api+' '+day+' code='+str(result.get('code')))
 data=result['data'];rows=[dict(zip(data['fields'],r)) for r in data['items']]
 assert rows and all(str(r['trade_date'])==day for r in rows)
 assert len(rows)==len({r['ts_code'] for r in rows})
 (out/(api+'-'+day+'.json')).write_bytes(payload)
 print(json.dumps({'api':api,'date':day,'rows':len(rows),'sha256':hashlib.sha256(payload).hexdigest(),'reviewed_symbol':[r for r in rows if r['ts_code'] in ('600185.SH','600567.SH','603778.SH')]},sort_keys=True),flush=True)
 time.sleep(1)
