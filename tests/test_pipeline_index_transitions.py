import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import pandas as pd

path=Path(__file__).resolve().parents[1]/'qlib/dump_index_weight.py'
spec=importlib.util.spec_from_file_location('tested_index_transitions',path)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class IndexTransitionsTest(unittest.TestCase):
    def test_continuous_membership_is_compact_but_absence_and_return_remain_separate(self):
        rows = [
            ('SZ000001', '2025-12-30', '2025-12-31'),
            ('SZ000001', '2026-01-01', '2026-01-02'),
            ('SZ000001', '2026-01-04', '2026-01-05'),
            ('SZ000002', '2025-12-30', '2026-01-05'),
        ]
        compact = module._coalesce_membership_intervals(reversed(rows))
        self.assertEqual(len(compact), 3)
        # Compare every date, including the day of absence, for both symbols.
        for day in pd.date_range('2025-12-30', '2026-01-05'):
            date = day.strftime('%Y-%m-%d')
            original = {s for s, start, end in rows if start <= date <= end}
            actual = {s for s, start, end in compact if start <= date <= end}
            self.assertEqual(actual, original, date)
        with self.assertRaisesRegex(ValueError, 'Overlapping'):
            module._coalesce_membership_intervals([
                ('SZ000001', '2026-01-01', '2026-01-03'),
                ('SZ000001', '2026-01-03', '2026-01-05'),
            ])

    @unittest.skipUnless(os.environ.get('DOLT_BIN') or shutil.which('dolt'),'Dolt engine unavailable')
    def test_real_dolt_detects_late_constituent_change_and_return_to_prior_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);db=root/'db';db.mkdir();out=root/'index'
            binary=os.environ.get('DOLT_BIN') or shutil.which('dolt')
            def run(*args):return subprocess.check_output([binary,*args],cwd=db,text=True)
            run('init','--name','Test','--email','test@localhost')
            run('sql','-q','CREATE TABLE ts_index_weight (index_code VARCHAR(16),stock_code VARCHAR(16),trade_date DATE,PRIMARY KEY(index_code,stock_code,trade_date))')
            base=[f'{i:06d}.SZ' for i in range(1,151)]
            changed=base[:-1]+['000151.SZ']
            values=','.join(f"('399300.SZ','{symbol}','{date}')" for date,symbols in [('2026-01-30',base),('2026-02-27',changed),('2026-03-31',base)] for symbol in symbols)
            run('sql','-q','INSERT INTO ts_index_weight VALUES '+values)
            engine=mock.Mock();session=[]
            cursor=engine.raw_connection.return_value.cursor.return_value
            cursor.execute.side_effect=lambda sql:session.append(sql) if sql.startswith('SET ') else None
            cursor.fetchone.return_value=None
            def read(sql,connection):
                result=json.loads(run('sql','-r','json','-q',';'.join(session+[sql])))
                return pd.DataFrame(result.get('rows', []))
            with mock.patch.dict(module.INDEX_MAP,{'csi300':'399300.SZ'},clear=True),mock.patch.dict(os.environ,{'QLIB_INDEX_DIR':str(out)}),mock.patch.object(module,'create_engine',return_value=engine),mock.patch.object(module.pd,'read_sql_query',side_effect=read):
                module.dump_all_to_sqlib_source(target_trade_date='2026-03-31')
            text=(out/'csi300.txt').read_text()
            self.assertIn('SZ000150\t2026-01-30\t2026-02-26\n',text)
            self.assertIn('SZ000150\t2026-03-31\t2026-03-31\n',text)
            self.assertIn('SZ000151\t2026-02-27\t2026-03-30\n',text)
            self.assertIn('SZ000001\t2026-01-30\t2026-03-31\n',text)
            self.assertEqual(len(text.splitlines()),152)

            with mock.patch.dict(module.INDEX_MAP,{'csi300':'399300.SZ'},clear=True),mock.patch.dict(os.environ,{'QLIB_INDEX_DIR':str(out)}),mock.patch.object(module,'create_engine',return_value=engine),mock.patch.object(module.pd,'read_sql_query',side_effect=read):
                module.dump_all_to_sqlib_source(target_trade_date='2026-03-30')
                before_official = (out/'csi300.txt').read_text()
            run('sql','-q','CREATE TABLE ts_index_constituent (index_code VARCHAR(16),stock_code VARCHAR(16),trade_date DATE,PRIMARY KEY(index_code,trade_date,stock_code))')
            run('sql','-q',"INSERT INTO ts_index_constituent VALUES ('399300.SZ','000152.SZ','2026-03-31')")
            cursor.fetchone.return_value=('ts_index_constituent',)
            with mock.patch.dict(module.INDEX_MAP,{'csi300':'399300.SZ'},clear=True),mock.patch.dict(os.environ,{'QLIB_INDEX_DIR':str(out)}),mock.patch.object(module,'create_engine',return_value=engine),mock.patch.object(module.pd,'read_sql_query',side_effect=read):
                module.dump_all_to_sqlib_source(target_trade_date='2026-03-31')
                self.assertIn('SZ000152\t2026-03-31\t2026-03-31\n',(out/'csi300.txt').read_text())
                self.assertNotIn('SZ000150\t2026-03-31\t2026-03-31\n',(out/'csi300.txt').read_text())
                module.dump_all_to_sqlib_source(target_trade_date='2026-03-30')
                self.assertEqual((out/'csi300.txt').read_text(),before_official)

if __name__=='__main__':unittest.main()
