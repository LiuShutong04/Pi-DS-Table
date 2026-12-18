"""Offline contract tests. Run with Python 3.12 and openpyxl, plus Node for the Pi integration test."""
import copy, json, os, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path
D=Path(__file__).resolve().parent
ROOT=D.parent
sys.path.insert(0,str(ROOT))
import harness as h
from deliverables import normalize, _xlsx
from protocol import read

def cli(*args):
    p=subprocess.run([sys.executable,'-B',str(ROOT/'harness.py'),*map(str,args)],cwd=ROOT,capture_output=True,text=True,
                     env={k:v for k,v in os.environ.items() if k in ('PATH','LANG','LC_ALL','TMPDIR','TEMP','TMP')})
    if p.returncode: raise AssertionError((p.returncode,p.stdout[-700:],p.stderr[-500:]))
    return p.stdout

class TestNative(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d=Path(self.tmp.name)
        self.sheet=self.d/'case.xlsx'
        self.sheet.write_bytes(_xlsx({'sheets':{'数据':[['数量','单价'],[3,7]],'损益':[['收入','毛利'],[None,None]]}},
                                      normalize({'type':'xlsx','name':'fixture.xlsx'})))
        self.tab={'id':'demo','prompt':'读数据，填损益 A2 的收入和 B2 的毛利。毛利率恒定为 25%。',
                  'capability':'模板补全','difficulty':'easy',
                  'resources':{'workbook':{'xlsx':'case.xlsx','write_ranges':{'损益':['A2:B2']}}},
                  'deliverable':{'type':'xlsx','name':'out.xlsx','sheets':['损益'],
                                 'required_ranges':{'损益':['A2:B2']}}}
        self.query={'id':'read','prompt':'求收入，交付 total','capability':'模型构建','difficulty':'medium',
                  'resources':{'账表':{'xlsx':'case.xlsx'},'说明':['无退款']},
                  'deliverable':{'type':'json','name':'out.json','required_keys':['total']}}
        self.legacy={'id':'plain','prompt':'给出合计 total','capability':'模型构建','difficulty':'hard',
                  'resources':{'表':[[10,20]]},'deliverable':{'type':'json','name':'model.json','required_keys':['total']}}
        self.source=self.d/'tasks.jsonl'
        self.config=read(ROOT/'config/protocol.json')
        self.dump(self.tab)
    def dump(self,*raw):
        self.source.write_text(''.join(json.dumps(t,ensure_ascii=False)+'\n' for t in raw),encoding='utf8')
    def plan(self,src):
        return h.verify(h.build(h.inputs(src),self.config,team=True))
    def test_equal_forms_and_frozen(self):
        orig=self.plan(self.source)
        meta={**self.tab,'write_ranges':self.tab['resources']['workbook']['write_ranges']}
        del meta['resources']
        self.sheet.with_suffix('.json').write_text(json.dumps(meta),encoding='utf8')
        self.assertEqual(orig,self.plan(self.sheet))
        self.assertEqual(orig,self.plan(self.d))
        z=self.d/'demo.zip'
        with zipfile.ZipFile(z,'w') as out:
            for f in (self.sheet,self.source): out.write(f,'inputs/'+f.name)
        self.assertEqual(orig,self.plan(z))
        self.sheet.write_bytes(b'broken')
        self.assertEqual(h.verify(orig),orig)
        with self.assertRaises(ValueError): self.plan(self.source)
        orig['tasks'][0]['task']['resources']['workbook']['__workbook__']['sha256']='0'*64
        with self.assertRaises(ValueError): h.verify(orig)
    def test_paths_and_contract(self):
        a=self.tab['resources']['workbook']
        (self.d/'link.xlsx').symlink_to(self.sheet)
        for wrong in ('../case.xlsx','/tmp/example.xlsx','C:/x.xlsx','link.xlsx','case.xlsm'):
            a['xlsx']=wrong
            self.dump(self.tab)
            with self.assertRaises(ValueError): self.plan(self.source)
        a['xlsx']='case.xlsx'
        a['write_ranges']={'损益':['A2']}
        self.dump(self.tab)
        with self.assertRaises(ValueError): self.plan(self.source)
        a.pop('write_ranges')
        self.dump(self.tab)
        with self.assertRaises(ValueError): self.plan(self.source)
        self.query['resources']['账表']['write_ranges']={'损益':['A2']}
        self.dump(self.query)
        with self.assertRaises(ValueError): self.plan(self.source)
    def test_mixed_parity(self):
        self.dump(self.legacy)
        plain=self.plan(self.source)
        self.dump(self.tab,self.query,self.legacy)
        combo=self.plan(self.source)
        self.assertNotEqual(plain['protocol_id'],combo['protocol_id'])
        self.assertEqual(plain['tasks'][0],next(t for t in combo['tasks'] if t['id']=='plain'))
        self.assertEqual(combo['summary']['workbooks'],2)
        self.assertTrue(all(e['budget']==self.config['tiers'][e['difficulty']] for e in combo['tasks']))
        self.assertNotIn('append',next(t for t in combo['tasks'] if t['id']=='demo')['task']['prompt'])
    @unittest.skipUnless((ROOT/'node_modules').is_dir(),'Pi runtime not installed')
    def test_pi(self):
        import openpyxl
        self.dump(self.tab,self.query,self.legacy)
        plan=self.d/'plan.json'
        cli('plan','--team','--input',self.source,'--out',plan)
        self.sheet.unlink()
        self.assertEqual(json.loads(cli('check','--plan',plan))['api_calls'],0)
        output=cli('simulate','--fail-first','1','--trace','--plan',plan,'--out',self.d)
        print(output[-1100:])
        run=next(self.d.glob('simulation-*'))
        a=read(run/'summary.json')
        self.assertEqual((a['http_requests'],a['reported_tokens'],a['complete']),(0,0,True))
        cli('report','--run',run,'--out',self.d/'report.json')
        rows=[json.loads(s) for s in (run/'predictions.jsonl').read_text().splitlines()]
        for row in rows:
            self.assertEqual((row['first_valid_attempt'],row['failed_attempts']),(2,1))
            self.assertNotIn('UEsDB', (run/row['attempt_dir']/'2/trace.json').read_text())
            if row['id']=='demo':
                wb=openpyxl.load_workbook(run/row['artifact']['path'])
                self.assertEqual(wb['损益']['A2'].value,1)
                self.assertEqual(wb['损益']['A2'].data_type,'n')
                self.assertEqual(wb['数据']['A2'].value,3)
                self.assertEqual(wb['损益']['B2'].value,1)
                wb.close()
if __name__=='__main__': unittest.main(verbosity=2)
