"""Original CP neutral two-piece geometry planner for 3456x2304 output.

Full-view/neutral calibration fixture only; no current lens/EIS or pixels.
"""
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT/'build/test-deps/unicorn-2.1.3'))
sys.path.insert(0,str(ROOT/'tools/reverse/video5002'))
import review_video5002_movie_tanz as tanz


def main():
    raw=tanz.CP.read_bytes()
    assert hashlib.sha256(raw).hexdigest()==tanz.SHA
    doc=json.loads(tanz.EXPORT.read_text(encoding='utf-8'))
    assert doc['official_cp_sha256']==tanz.SHA
    for row in doc['tables']+doc['windows']+[c for f in doc['functions'] for c in f['chunks']]:
        at=int(row['file'],0)
        data=bytes.fromhex(row['bytes_hex'])
        assert at==int(row['va'],0)-tanz.BASE and raw[at:at+len(data)]==data
    rows=[tanz.execute(raw,doc,(4352,2904),(3456,2304),fill,split=2) for fill in (0,165)]
    assert all(r['return_code']==0 for r in rows)
    assert rows[0]['result_hex']==rows[1]['result_hex']
    for a,b in zip(rows[0]['dst_group_builder_fixture'],rows[1]['dst_group_builder_fixture']):
        assert a['written_bytes_hex']==b['written_bytes_hex']
    print(json.dumps(dict(status='PASS_OFFLINE_ONLY',official_cp_sha256=tanz.SHA,
        export_sha256=hashlib.sha256(tanz.EXPORT.read_bytes()).hexdigest(),
        source=[4352,2904],target=[3456,2304],prefills_equal=True,result=rows[0],
        scope='Original CPU request/solver/export/check with neutral full-view fixture; real lens crop, DMA and pixels unverified'),indent=2))


if __name__=='__main__':main()
