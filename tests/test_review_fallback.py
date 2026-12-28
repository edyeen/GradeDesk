import json
import unittest
from unittest.mock import patch

from core.dual_review import collect_usage, shared_reviewer
from core.engine import call_model, probe_key
from core.grading_modes import FLASH_URL, connections
from core.spending import SpendingStop


RELAY='https://relay.invalid/v1'


class ReviewFallbackTests(unittest.TestCase):
    def routes(self):
        base=dict(timeout_seconds=60,max_calls=15,token_stop=1000)
        return connections(base,'official-key',RELAY,'relay-key','precise')

    def test_dns_failure_switches_and_relay_cools_while_initial_model_is_unchanged(self):
        grader,reviewer,_=self.routes()
        audit=shared_reviewer(grader,reviewer)
        routes=[]
        def network(config,prompt,pages):
            routes.append((config['url'],config['model'],config['key']))
            if config['url']==RELAY:
                return '',dict(transport_failure='域名解析失败')
            return '{"items":[]}',dict(http_status=200,usage={'total_tokens':3})
        with patch('core.engine._call_model_network',side_effect=network):
            _,first=call_model(audit,'first',[])
            _,second=call_model(audit,'second',[])
            call_model(grader,'initial',[])
        self.assertEqual(routes,[(RELAY,'gpt-6-luna','relay-key'),(FLASH_URL,'qwen3.7-plus','official-key'),
                                 (FLASH_URL,'qwen3.7-plus','official-key'),(FLASH_URL,'qwen3.8-flash','official-key')])
        self.assertEqual(first['fallback_model'],'qwen3.7-plus')
        self.assertTrue(second['fallback_cooldown'])
        self.assertEqual(grader['_meter']['calls'],4)
        usage=collect_usage([{**first,'model_role':'review'}])['review']
        self.assertEqual((usage['requests'],usage['tokens']),(2,3))

    def test_valid_uncertainty_and_explicit_auth_failure_are_reported_directly(self):
        grader,reviewer,_=self.routes()
        for raw,record in [('{"items":[{"uncertain":true}]}',dict(http_status=200)),
                           ('',dict(http_status=401,error='未授权'))]:
            with patch('core.engine._call_model_network',return_value=(raw,record)) as network:
                out,log=call_model(shared_reviewer(grader,reviewer),str(record),[])
            self.assertEqual(out,raw)
            self.assertNotIn('fallback_model',log)
            network.assert_called_once()

    def test_arbitration_fallback_uses_distinct_model_and_shared_budget(self):
        grader,_,_=self.routes()
        breaker=shared_reviewer(grader,grader['_tie_breaker'])
        self.assertEqual(breaker['_review_fallback']['model'],'qwen3.8-max')
        breaker['max_calls']=1
        with patch('core.engine._call_model_network',return_value=('',dict(http_status=429,error='限流'))) as net:
            with self.assertRaises(SpendingStop):call_model(breaker,'tie',[])
        net.assert_called_once()

    def test_key_probe_uses_only_the_given_key_and_checks_image_result(self):
        cfg=dict(url=RELAY,model='vision',provider='relay',key='test-selected',max_calls=1)
        with patch('secrets.randbelow',return_value=1234), \
             patch('core.engine._call_model_network',return_value=(json.dumps({'digits':'11234'}),dict(http_status=200))) as net:
            self.assertEqual(probe_key(cfg),'连接和读图正常')
        self.assertEqual(net.call_args.args[0]['key'],'test-selected')
        self.assertEqual(len(net.call_args.args[2]),1)
