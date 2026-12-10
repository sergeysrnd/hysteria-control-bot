"""Run the offline fault campaign, optionally retaining structured evidence."""
import argparse
import datetime
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))


class Results(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.records=[]

    def addSuccess(self,test):
        super().addSuccess(test);self.records.append({'test':test.id(),'status':'passed'})

    def addFailure(self,test,error):
        super().addFailure(test,error);self.records.append({'test':test.id(),'status':'failed','detail':self._exc_info_to_string(error,test)})

    def addError(self,test,error):
        super().addError(test,error);self.records.append({'test':test.id(),'status':'error','detail':self._exc_info_to_string(error,test)})

    def addSubTest(self,test,subtest,error):
        super().addSubTest(test,subtest,error)
        if error:
            self.records.append({'test':subtest.id(),'status':'failed','detail':self._exc_info_to_string(error,test)})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),pattern='test_failures.py')
    result=unittest.TextTestRunner(verbosity=2,resultclass=Results).run(suite)
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        report={'checked_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'scope':'offline only; injected failures; no production calls',
                'tests':result.testsRun,'passed':result.wasSuccessful(),'failures':len(result.failures),
                'errors':len(result.errors),'cases':result.records}
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return 0 if result.wasSuccessful() else 1


if __name__=='__main__':raise SystemExit(main())
