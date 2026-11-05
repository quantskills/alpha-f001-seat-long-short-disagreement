import ast
import datetime
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]

def functions(relative, names, **context):
    source=ast.parse((ROOT/relative).read_text(encoding="utf-8"))
    nodes=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)]
    nodes.extend(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in names)
    namespace={"pd":pd,"datetime":datetime,"sys":sys,**context}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),relative,"exec"),namespace)
    return namespace

class MigrationTests(unittest.TestCase):
    def test_current_sdk_contract_ids_become_continuous_ids(self):
        sdk=Mock()
        sdk.get_future_daily_post.return_value=pd.DataFrame([{"symbol":"A2601.DCE","dominant_id":"A_dominant.DCE","date":"20260102","close":123.0}])
        ns=functions("开发产物/scripts/backtest.py",{"load_real_quotes","normalize_quotes"},_get_env=lambda key:"test",build_dominant_symbol_map=lambda df:{"A":"A_DOMINANT.DCE"},normalize_date=lambda x:pd.to_datetime(x))
        with patch.dict(sys.modules,{"panda_data":sdk}):
            result=ns["load_real_quotes"](pd.DataFrame(),["A"],"20260101","20260102")
        self.assertEqual(sdk.get_future_daily_post.call_args.kwargs["underlying_symbol"],["A"])
        self.assertEqual(result["symbol"].tolist(),["A_DOMINANT.DCE"])

if __name__ == "__main__":
    unittest.main()
