import json, pathlib, sys, unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import research_build as b

class TestResearch(unittest.TestCase):
    def test_rates(self):
        x=b.parse_rates(b'Date,2 Yr,5 Yr,7 Yr,10 Yr,30 Yr\n01/02/2025,4,4,4,4,4\n')
        self.assertEqual(x,[['2025-01-02',4.,4.,4.,4.,4.]])
        with self.assertRaises(ValueError): b.parse_rates(b'Date,2 Yr,5 Yr,7 Yr,10 Yr,30 Yr\n01/02/2025,4,4,4,bad,4\n')
    def test_merge(self):
        old=[['2025-01-01',1],['2025-01-02',2]]
        self.assertEqual(b.merge(old,[['2025-01-02',3],['2025-01-03',4]]),[['2025-01-01',1],['2025-01-02',3],['2025-01-03',4]])
        with self.assertRaises(ValueError): b.merge(old,[['2025-01-01',3]])
    def test_perf(self):
        r=dict(indexCode='H20955',indexNameCnAll='中证全收益指数',tradeDate='20250102',close=100)
        with self.assertRaises(ValueError): b.parse_perf(json.dumps([r]*10),'H20955')
        with self.assertRaises(ValueError): b.parse_perf(json.dumps([r]),'H20269')
    def test_nav(self):
        h='富国全球债券（QDII）人民币A 100050 <p>单位净值(2025-01-02)</p><strong>1.2340</strong><p>累计净值</p><strong>1.4567</strong>'
        self.assertEqual(b.parse_nav(h.encode()),[['2025-01-02',1.234,1.4567]])
        with self.assertRaises(ValueError): b.parse_nav(h.replace('100050','100051').encode())
    def test_fx(self):
        rows=['observation_date,DEXCHUS']+[f'2025-01-{i:02d},6.1' for i in range(1,12)]+['2025-01-12,.']
        self.assertEqual(len(b.parse_fx(('\n'.join(rows)).encode())),11)
    def test_public_artifacts(self):
        p=pathlib.Path(__file__).resolve().parents[1]/'public'
        d=json.loads((p/'cn_dividend.json').read_text());v=json.loads((p/'us_bond.json').read_text())
        self.assertEqual(d['schema'],'cn_dividend');self.assertEqual(v['schema'],'us_bond')
        for c in b.INDEXES: self.assertGreaterEqual(len(d['indicators'][c]['rows']),10)
        for c in b.TR_CODES: self.assertGreaterEqual(len(d['total_return'][c]['rows']),10)
        for k in ('nominal','real','nav','fx'): self.assertTrue(v[k]['rows'])
if __name__=='__main__':unittest.main()
