"""只学时长：已完成和断点不能缩短预算，也不能再次作答。"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from unipus_guard.config import AppConfig
from unipus_guard.dwell import DwellResult
from unipus_guard.navigator import Plan, build_plan
from unipus_guard.outline import Node, Outline
from unipus_guard.runner import Runner


class TimeOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.cfg=AppConfig();self.cfg.state_dir=self.tmp.name
        self.cfg.target.time_only=True
        self.cfg.target.rotate_minutes=0
        self.cfg.answer.mode='api';self.cfg.answer.submit=True
        self.cfg.dwell.seconds=30
        self.clock=0
        self.runner=Runner(self.cfg,logger=Mock(),stop_event=threading.Event())
        self.runner._deadline=90
        self.runner.timing=Mock(required=False)
        self.nav=Mock();self.nav.current_active_title.return_value='Exercise 1'
        self.nav.open.return_value=True;self.nav.node_done.return_value=True
        self.nodes=[Node(1,0,'node',1,'Unit 1',1,'Section A','Exercise 1',done=True),
                    Node(2,1,'node',1,'Unit 1',1,'Section A','Exercise 2',done=True)]

    def run_plan(self,nodes):
        seen=[]
        def dwell(page,cfg,*args,**kwargs):
            def run(**probes):
                seen.append(cfg)
                self.clock+=cfg.seconds
                return DwellResult(cfg.seconds,True,'到达本节点时长')
            return Mock(run=run)
        with patch('unipus_guard.runner.time.time',side_effect=lambda:self.clock), \
                patch('unipus_guard.runner.Dweller',side_effect=dwell), \
                patch('unipus_guard.runner.AnswerEngine') as engine:
            self.runner._run_nodes(Mock(),self.nav,Mock(),Mock(),Plan(nodes=nodes),{n.key for n in nodes})
            engine.return_value.solve.assert_not_called()
        return seen

    def test_completed_required_nodes_survive_unfinished_filter(self):
        self.cfg.target.only_unfinished=True
        self.assertEqual(len(build_plan(Outline(self.nodes),self.cfg.target)),2)

    def test_completed_and_checkpointed_nodes_repeat_until_budget(self):
        seen=self.run_plan(self.nodes)
        self.assertEqual(self.clock,90)
        self.assertEqual(len(seen),3)
        self.assertTrue(all(not cfg.advance_when_done for cfg in seen))

    def test_single_completed_node_stays_for_remaining_budget(self):
        seen=self.run_plan(self.nodes[:1])
        self.assertEqual(self.clock,90)
        self.assertEqual(len(seen),1)
        self.assertFalse(seen[0].advance_when_done)

    def test_ignored_completion_checkpoint_is_preserved(self):
        plan=Plan(nodes=self.nodes)
        path=Path(self.tmp.name)/'checkpoint.json'
        path.write_text(json.dumps({'plan_hash':self.runner._plan_hash(plan),
                                  'completed':[n.key for n in self.nodes]}))
        before=path.read_bytes()
        self.assertEqual(self.runner._load_checkpoint(plan),set())
        self.assertEqual(path.read_bytes(),before)

    def test_time_only_cli_forces_answers_and_submit_off(self):
        from unipus_guard.cli import build_parser,build_config
        args=build_parser().parse_args(['guard','--time-only','--answer-mode','api_then_llm','--submit'])
        cfg=build_config(args)
        self.assertTrue(cfg.target.time_only)
        self.assertEqual(cfg.answer.mode,'off')
        self.assertFalse(cfg.answer.submit)

    def test_reentering_same_node_restarts_official_session(self):
        active=[True];visits=[]
        page=Mock()
        page.reload.side_effect=lambda **_:active.__setitem__(0,True)
        self.runner._wait_outline=Mock(return_value=Outline(self.nodes[:1]))
        self.runner.timing=Mock(required=True)
        def started(**_):
            if not active[0]:raise RuntimeError('官网计时仍为 STATE_STOP')
            return True
        self.runner.timing.wait_started.side_effect=started
        def flush():active[0]=False;return True
        self.runner.timing.flush.side_effect=flush
        def dwell(page,cfg,*args,**kwargs):
            def run(**_):
                seconds=10 if not visits else cfg.seconds
                if not visits:self.runner._pending_cmd='next_unit'
                visits.append(seconds);self.clock+=seconds
                return DwellResult(seconds,True,'收到换节指令' if len(visits)==1 else '到达本节点时长')
            return Mock(run=run)
        with patch('unipus_guard.runner.time.time',side_effect=lambda:self.clock), \
                patch('unipus_guard.runner.Dweller',side_effect=dwell):
            self.runner._run_nodes(page,self.nav,Mock(),Mock(),Plan(nodes=self.nodes[:1]),set())
        self.assertEqual(visits,[10,80])
        self.assertEqual(self.clock,90)
        page.reload.assert_called_once()


if __name__=='__main__':unittest.main()
