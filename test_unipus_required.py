"""必修过滤须使用教师策略和实际叶节点，不能用成绩或父章节推断。"""
import importlib.util
import inspect
import logging
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from unipus_guard.config import AppConfig
from unipus_guard.navigator import build_plan, Navigator
from unipus_guard.outline import Node, Outline

if importlib.util.find_spec('unipus_guard.requirements'):
    from unipus_guard.requirements import extract_required_outline
else:
    extract_required_outline = None


class RequiredPlanTests(unittest.TestCase):
    def test_cli_opt_in_and_legacy_config_default(self):
        from unipus_guard.cli import build_parser, build_config
        self.assertFalse(AppConfig.from_dict({'target':{'units':'2-4'}}).target.only_required)
        args=build_parser().parse_args(['guard','--only-required','--units','2-4'])
        cfg=build_config(args)
        self.assertTrue(cfg.target.only_required)
        self.assertEqual(cfg.target.units,'2-4')

    def node(self, idx, required, **kwargs):
        node=Node(idx,idx-1,'node',1,'Unit 1',1,'Section A',str(idx),**kwargs)
        node.required=required
        return node

    def test_only_explicitly_required_nodes_are_planned(self):
        cfg=AppConfig().target;cfg.only_required=True
        plan=build_plan(Outline([self.node(1,False),self.node(2,True)]),cfg)
        self.assertEqual([n.idx for n in plan.nodes],[2])

    def test_unknown_requirement_in_selected_scope_stops_plan(self):
        cfg=AppConfig().target;cfg.only_required=True
        with self.assertRaisesRegex(RuntimeError,'必修'):
            build_plan(Outline([self.node(1,True),self.node(2,None)]),cfg)

    def test_no_required_does_not_fall_back_to_optional(self):
        cfg=AppConfig().target;cfg.only_required=True
        plan=build_plan(Outline([self.node(1,False)]),cfg)
        self.assertEqual(plan.nodes,[])
        self.assertTrue(any('必修' in note for note in plan.notes))

    def test_explicit_all_content_mode_preserves_legacy_plan(self):
        cfg=AppConfig().target;cfg.only_required=False
        self.assertEqual(len(build_plan(Outline([self.node(1,None),self.node(2,False)]),cfg)),2)

    def test_required_done_is_included_unless_unfinished_filter_enabled(self):
        cfg=AppConfig().target;cfg.only_required=True
        self.assertEqual(len(build_plan(Outline([self.node(1,True,done=True)]),cfg)),1)
        cfg.only_unfinished=True
        self.assertEqual(len(build_plan(Outline([self.node(1,True,done=True)]),cfg)),0)


class RequiredBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from unipus_guard.selftest import start_fixture_server
        cls.server,url=start_fixture_server();cls.base=url.rsplit('/',1)[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close()

    def setUp(self):
        self.assertIsNotNone(extract_required_outline,'必须读取官网的具体叶节点策略')
        from unipus_guard.browser import launch
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.cfg=AppConfig();self.cfg.browser.headless=True
        self.cfg.browser.profile_dir=str(Path(self.tmp.name)/'profile')
        self.browser=launch(self.cfg.browser,logging.getLogger('required-fixture'))
        self.addCleanup(self.browser.close)
        self.page=self.browser.page;self.page.goto(self.base+'/unipus-required.html')

    def test_parent_required_does_not_include_optional_children(self):
        outline=extract_required_outline(self.page)
        self.cfg.target.only_required=True
        plan=build_plan(outline,self.cfg.target)
        self.assertEqual([n.leaf_id for n in plan.nodes],['practice','cloze','other-practice'])
        self.assertIn('Word building',plan.nodes[0].path)

    def test_leaf_navigation_and_completion_use_ids_not_duplicate_titles(self):
        outline=extract_required_outline(self.page)
        first=next(n for n in outline.nodes if n.leaf_id=='practice')
        second=next(n for n in outline.nodes if n.leaf_id=='other-practice')
        nav=Navigator(self.page)
        self.assertTrue(nav.open(first,timeout=2))
        self.assertTrue(nav.node_done(first))
        self.assertFalse(nav.node_done(second))
        self.assertTrue(nav.open(second,timeout=2))
        self.assertEqual(self.page.evaluate('window.visits'),['practice','other-practice'])
        self.assertNotEqual(first.key,second.key)

    def test_missing_metadata_stops_instead_of_treating_all_nodes_as_required(self):
        self.page.evaluate("delete document.querySelector('.pc-slider-content-menu')['__reactFiber$fixture']")
        with self.assertRaisesRegex(RuntimeError,'必修'):
            extract_required_outline(self.page,timeout=0)

    def test_changed_requirement_stops_before_entering(self):
        outline=extract_required_outline(self.page)
        node=next(n for n in outline.nodes if n.leaf_id=='practice')
        self.page.evaluate('window.menu.state.unitProgressData[0].leafs.practice.strategies.required=false')
        with self.assertRaisesRegex(RuntimeError,'必修'):
            Navigator(self.page).open(node,timeout=1)
        self.assertEqual(self.page.evaluate('window.visits'),[])

    def test_missing_requirement_after_plan_stops_before_entering(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate('delete window.menu.state.unitProgressData[0].leafs.practice')
        with self.assertRaisesRegex(RuntimeError,'必修'):
            Navigator(self.page).open(node,timeout=1)
        self.assertEqual(self.page.evaluate('window.visits'),[])

    def test_changed_book_stops_before_entering(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("window.menu.props.course.rootNode.id='other-book'")
        with self.assertRaisesRegex(RuntimeError,'必修'):
            Navigator(self.page).open(node,timeout=1)

    def test_requirement_disappearing_during_navigation_stops(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("""() => {const open=window.menu.handleRoute;
            window.menu.handleRoute=function(...args){open.apply(this,args);
                delete this.state.unitProgressData[0].leafs.practice.strategies.required;};
        }""")
        with self.assertRaisesRegex(RuntimeError,'必修'):
            Navigator(self.page).open(node,timeout=1)

    def test_required_open_failure_does_not_click_unfiltered_next(self):
        from unipus_guard.runner import Runner
        cfg=self.cfg;cfg.target.only_required=True;cfg.state_dir=str(Path(self.tmp.name)/'state')
        runner=Runner(cfg,logger=Mock())
        outline=extract_required_outline(self.page);plan=build_plan(outline,cfg.target)
        nav=Mock();nav.current_active_title.return_value='';nav.open.return_value=False
        runner._run_nodes(self.page,nav,Mock(),Mock(),plan,set())
        nav.click_next.assert_not_called()

    def test_current_leaf_check_detects_optional_navigation(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        nav=Navigator(self.page)
        self.assertTrue(nav.open(node,timeout=2))
        self.assertTrue(nav.is_current_required(node))
        self.page.evaluate("window.menu.props.currentId='learning'")
        self.assertFalse(nav.is_current_required(node))

    def test_partial_strategy_response_is_not_silently_skipped(self):
        self.page.evaluate('delete window.menu.state.unitProgressData[0].leafs.practice.strategies.required')
        with self.assertRaisesRegex(RuntimeError,'必修'):
            extract_required_outline(self.page,timeout=0)

    def test_missing_metadata_outside_selected_units_does_not_block(self):
        self.page.evaluate('window.menu.state.unitProgressData.pop()')
        self.cfg.target.only_required=True;self.cfg.target.units='1'
        outline=extract_required_outline(self.page,timeout=0,target=self.cfg.target)
        self.assertEqual([n.leaf_id for n in build_plan(outline,self.cfg.target).nodes],['practice','cloze'])

    def test_unknown_flag_value_stops(self):
        self.page.evaluate("window.menu.state.unitProgressData[0].leafs.practice.strategies.required='unknown'")
        with self.assertRaisesRegex(RuntimeError,'必修'):
            extract_required_outline(self.page,timeout=0)

    def test_navigation_waits_for_body_not_just_menu_id(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("""() => {window.menu.handleRoute=function(unit,leaf){
            this.props.currentId=leaf.id;location.hash='courseware/'+unit+'/'+leaf.id;
            setTimeout(()=>{document.querySelector('#content').textContent='Loaded '+leaf.id},1200);
        }}""")
        self.assertTrue(Navigator(self.page).open(node,timeout=3))
        self.assertEqual(self.page.locator('#content').inner_text(),'Loaded practice')

    def test_paginated_required_route_is_supported(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("""() => {const open=window.menu.handleRoute;
            window.menu.handleRoute=function(...args){open.apply(this,args);location.hash+='/p_2';};
        }""")
        nav=Navigator(self.page)
        self.assertTrue(nav.open(node,timeout=2))
        self.assertTrue(nav.is_current_required(node))

    def test_plain_loading_placeholder_is_not_ready_content(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("""() => {window.menu.handleRoute=function(unit,leaf){
            this.props.currentId=leaf.id;location.hash='courseware/'+unit+'/'+leaf.id;
            document.querySelector('#content').textContent='Loading...';
            setTimeout(()=>{document.querySelector('#content').textContent='Loaded '+leaf.id},1200);
        }}""")
        self.assertTrue(Navigator(self.page).open(node,timeout=3))
        self.assertEqual(self.page.locator('#content').inner_text(),'Loaded practice')

    def test_global_loading_mask_blocks_ready_content(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        self.page.evaluate("""() => {const open=window.menu.handleRoute;
            window.menu.handleRoute=function(...args){open.apply(this,args);
                const mask=document.createElement('div');mask.className='ant-spin-spinning';mask.textContent='Loading...';
                document.body.append(mask);setTimeout(()=>mask.remove(),1200);};
        }""")
        self.assertTrue(Navigator(self.page).open(node,timeout=3))
        self.assertEqual(self.page.locator('.ant-spin-spinning').count(),0)

    def test_url_change_before_menu_update_stops_required_guard(self):
        node=next(n for n in extract_required_outline(self.page).nodes if n.leaf_id=='practice')
        nav=Navigator(self.page)
        self.assertTrue(nav.open(node,timeout=2))
        self.page.evaluate("location.hash='courseware/u1/learning'")
        self.assertFalse(nav.is_current_required(node))

    def test_popup_navigation_is_checked_before_answering(self):
        from unipus_guard.runner import Runner
        self.cfg.target.only_required=True;self.cfg.answer.mode='api'
        self.cfg.state_dir=str(Path(self.tmp.name)/'state')
        plan=build_plan(extract_required_outline(self.page),self.cfg.target)
        popups=Mock()
        popups.sweep.side_effect=lambda _:self.page.evaluate("window.menu.props.currentId='learning'")
        with patch('unipus_guard.runner.AnswerEngine') as engine:
            with self.assertRaisesRegex(RuntimeError,'必修'):
                Runner(self.cfg,logger=Mock())._run_nodes(self.page,Navigator(self.page),popups,Mock(),plan,set())
            engine.return_value.solve.assert_not_called()

    def test_runner_only_dwells_on_required_leaves(self):
        from unipus_guard.runner import Runner
        cfg=self.cfg;cfg.target.only_required=True
        cfg.state_dir=str(Path(self.tmp.name)/'state');cfg.log_dir=str(Path(self.tmp.name)/'logs')
        cfg.dwell.seconds=.1;cfg.dwell.min_seconds=.1
        runner=Runner(cfg,logger=Mock(),stop_event=threading.Event())
        outline=extract_required_outline(self.page);plan=build_plan(outline,cfg.target)
        runner._run_nodes(self.page,Navigator(self.page),Mock(sweep=Mock(return_value=0)),Mock(),plan,set())
        self.assertEqual(self.page.evaluate('window.visits'),['practice','cloze','other-practice'])

    def test_time_only_revisits_completed_required_content(self):
        import time
        from unipus_guard.runner import Runner
        self.page.evaluate('window.menu.state.unitProgressData[0].leafs.cloze.state.pass=1')
        cfg=self.cfg;cfg.target.only_required=True;cfg.target.time_only=True
        cfg.target.only_unfinished=True;cfg.target.units='1';cfg.target.max_nodes=3
        cfg.state_dir=str(Path(self.tmp.name)/'state');cfg.dwell.seconds=.1
        cfg.answer.mode='api'
        runner=Runner(cfg,logger=Mock());runner._deadline=time.time()+30
        plan=build_plan(extract_required_outline(self.page),cfg.target)
        runner._run_nodes(self.page,Navigator(self.page),Mock(sweep=Mock(return_value=0)),Mock(),plan,
                          {node.key for node in plan.nodes})
        self.assertEqual(self.page.evaluate('window.visits'),['practice','cloze','practice'])
        self.assertTrue(all(result.answered==0 and not result.submitted for result in runner.results))


class RequiredBoundaryTests(unittest.TestCase):
    def test_popup_cannot_move_player_to_optional_content(self):
        from unipus_guard.config import DwellConfig
        from unipus_guard.dwell import Dweller
        active=[True];popups=Mock();player=Mock()
        def sweep(_):active[0]=False;return 1
        popups.sweep.side_effect=sweep
        with self.assertRaisesRegex(RuntimeError,'必修'):
            Dweller(Mock(),DwellConfig(),popups,player,node_guard=lambda:active[0]).run()
        player.enforce.assert_not_called()

    def test_answer_provider_navigation_is_checked_before_filling(self):
        from unipus_guard.answer import AnswerEngine
        from unipus_guard.config import AnswerConfig
        active=[True]
        self.assertIn('node_guard',inspect.signature(AnswerEngine).parameters)
        engine=AnswerEngine(Mock(),AnswerConfig(mode='llm'),node_guard=lambda:active[0])
        engine._wait_question=Mock(return_value=True)
        engine.filler=Mock();engine.filler.detect.return_value=Mock(kind='blank',answer_slots=1)
        def answers(_):active[0]=False;return ['word'],'llm'
        engine._answers_for=answers
        with patch('unipus_guard.answer.dismiss_blockers'),self.assertRaisesRegex(RuntimeError,'必修'):
            engine.solve()
        engine.filler.fill.assert_not_called()


if __name__=='__main__':unittest.main()
