"""读取当前教材已加载的官网必修策略，通过原有目录处理器定位具体内容。"""
from __future__ import annotations

import time

from .outline import Node, Outline, _frames
from .config import parse_index_spec

# 官方目录用 unitProgressData[].leafs[id].strategies.required 绘制“是否必修”。
# 只读取这个目录组件的课程树与策略，不读取账号、Cookie 或答题数据。
MENU_JS = r"""
const roots = document.querySelectorAll('.pc-slider-content-menu, .pc-slider-menu, .pc-slider-content');
let menu = null;
for (const root of roots) {
  for (let el = root; el && !menu; el = el.parentElement) {
    const key = Object.keys(el).find(k => k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
    let fiber = key && el[key];
    for (let depth = 0; fiber && depth < 60; depth++, fiber = fiber.return) {
      const instance = fiber.stateNode;
      if (instance?.props?.course?.rootNode && Array.isArray(instance?.state?.unitProgressData)
          && typeof instance.handleRoute === 'function') {menu = instance; break;}
    }
  }
  if (menu) break;
}
if (!menu) return {error:'无法读取当前教材的必修标记，官网目录结构可能已更新。'};
const units = menu.props.course.rootNode.children || [];
const bookId = String(menu.props.course.rootNode.id || '');
const progress = new Map(menu.state.unitProgressData.map(p => [String(p.unit_id), p]));
const flag = value => value === true || value === 1 || value === '1';
const knownFlag = value => [true,false,1,0,'1','0'].includes(value);
const routeParts=location.hash.split('?')[0].split('/').filter(Boolean);
if (/^p_\d+$/.test(routeParts.at(-1)||'')) routeParts.pop();
const routeLeaf=routeParts.at(-1)||'';
const text = html => new DOMParser().parseFromString(String(html || ''), 'text/html').body.textContent.trim();
const findLeaf = (tree, id) => {
  if (String(tree.id) === id && ['group','link'].includes(tree.category)) return tree;
  for (const child of tree.children || []) {const hit = findLeaf(child,id); if (hit) return hit;}
  return null;
};
"""

CATALOG_JS = '() => {' + MENU_JS + r"""
if (!units.length)
  return {error:'必修策略尚未加载完整，请重新登录并等待课程目录加载。'};
const nodes=[];
units.forEach((unit, unitIndex) => {
  const data=progress.get(String(unit.id)); let sectionIndex=0;
  const walk=(tree, labels, sectionTitle='') => {
    if (tree.category === 'section') {sectionIndex++; sectionTitle=text(tree.name);}
    const path=[...labels,text(tree.name)].filter(Boolean);
    if (['group','link'].includes(tree.category)) {
      const item=data?.leafs?.[tree.id]; const strategy=item?.strategies;
      const required=strategy && knownFlag(strategy.required)
        ? flag(strategy.required) : null;
      nodes.push({idx:nodes.length+1,dom:-1,role:'required-leaf',unit_idx:unitIndex+1,
        unit_title:text([unit.caption,unit.name].filter(Boolean).join(' ')),
        section_idx:Math.max(1,sectionIndex),section_title:sectionTitle,
        title:text(tree.name),required,unit_id:String(unit.id),leaf_id:String(tree.id),book_id:bookId,
        labels:path,locked:!flag(item?.state?.perm),done:flag(item?.state?.pass),
        active:String(menu.props.currentId)===String(tree.id)});
      return;
    }
    for (const child of tree.children || []) walk(child,path,sectionTitle);
  };
  for (const tree of unit.children || []) walk(tree,[]);
});
return {nodes};
}"""

OPEN_JS = '(target) => {' + MENU_JS + r"""
if (target.book_id !== bookId) return {error:'当前教材已改变，已停止必修学习。'};
const unit=units.find(u => String(u.id)===target.unit_id);
const leaf=unit && findLeaf(unit,target.leaf_id);
const item=progress.get(target.unit_id)?.leafs?.[target.leaf_id];
if (!leaf || !knownFlag(item?.strategies?.required) || !flag(item.strategies.required))
  return {error:'当前课项的必修标记已改变或无法读取，已停止必修学习。'};
if (!flag(item?.state?.perm)) return {ok:false};
if (String(menu.props.currentId)!==target.leaf_id)
  menu.handleRoute(unit.id,leaf,menu.state.unitProgressData,menu.props.mode);
return {ok:true};
}"""

STATE_JS = '(target) => {' + MENU_JS + r"""
const item=progress.get(target.unit_id)?.leafs?.[target.leaf_id];
return {current:target.book_id===bookId && String(menu.props.currentId)===target.leaf_id && routeLeaf===target.leaf_id,
  required:flag(item?.strategies?.required),allowed:flag(item?.state?.perm),done:flag(item?.state?.pass)};
}"""

# Exclude the menu, header, and ticking media clocks when checking SPA readiness.
BODY_JS = r"""() => {
const root=document.querySelector('#main-content, .pc-content-container, main, [role="main"], #content');
if (!root) return {ready:false,signature:''};
const visible=el => {const r=el.getBoundingClientRect(); const s=getComputedStyle(el);
  return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';};
const loading=[...document.querySelectorAll('[aria-busy="true"], .ant-spin-spinning, .loading')].some(visible);
const text=(root.innerText||'').replace(/\b\d{1,2}:\d{2}(?::\d{2})?\b/g,'').replace(/\s+/g,' ').trim();
const placeholder=/^(?:loading|加载中|正在加载)[\s.…!！]*$/i.test(text);
const media=[...root.querySelectorAll('video,audio,iframe,img')].map(el=>el.currentSrc||el.src||'');
const inputs=root.querySelectorAll('input,textarea,[contenteditable="true"]').length;
return {ready:visible(root) && !loading && !placeholder && !!(text||media.some(Boolean)||inputs),
  signature:JSON.stringify([text,media,inputs])};
}"""


def extract_required_outline(page, timeout=10, stop_event=None, target=None):
    deadline = time.monotonic() + timeout
    error = '无法读取当前教材的必修标记，已停止。'
    units = parse_index_spec(target.units) if target else None
    sections = parse_index_spec(target.sections) if target else None
    while True:
        if stop_event is not None and stop_event.is_set():
            return Outline()
        for frame in _frames(page):
            try:
                result = frame.evaluate(CATALOG_JS)
            except Exception:
                continue
            if not isinstance(result, dict):
                continue
            if 'nodes' in result:
                nodes = [Node(**{**row, 'labels':tuple(row['labels'])}) for row in result['nodes']]
                unknown = [node for node in nodes if node.required is None
                           and (units is None or node.unit_idx in units)
                           and (sections is None or node.section_idx in sections)]
                if not unknown:
                    return Outline(nodes, source='official-requirements')
                error = f'“{unknown[0].path}”的官网必修标记尚未加载完整，已停止。'
                continue
            error = result.get('error') or error
        if time.monotonic() >= deadline:
            raise RuntimeError(error + ' 不会自动改为学习全部内容。')
        page.wait_for_timeout(500)


def leaf_state(page, node):
    for frame in _frames(page):
        try:
            result = frame.evaluate(STATE_JS, _target(node))
            if isinstance(result, dict) and 'current' in result:
                return result
        except Exception:
            continue
    return {}


def open_required_leaf(page, node, timeout):
    found_catalog = False
    for frame in _frames(page):
        try:
            before = frame.evaluate(BODY_JS)
            state = frame.evaluate(STATE_JS, _target(node))
            if not isinstance(state, dict) or 'current' not in state:
                continue
            found_catalog = True
            was_current = state.get('current')
            result = frame.evaluate(OPEN_JS, _target(node))
            if isinstance(result, dict) and result.get('error'):
                raise RuntimeError(result['error'])
            if not isinstance(result, dict) or not result.get('ok'):
                continue
            deadline = time.monotonic() + timeout
            last_signature = None
            stable_since = time.monotonic()
            while time.monotonic() < deadline:
                state = frame.evaluate(STATE_JS, _target(node))
                if not state.get('required'):
                    raise RuntimeError('导航期间必修标记已改变或无法读取，已停止必修学习。')
                body = frame.evaluate(BODY_JS)
                ready = (state.get('current') and state.get('required') and state.get('allowed')
                         and body.get('ready')
                         and (was_current or body.get('signature') != before.get('signature')))
                signature = body.get('signature') if ready else None
                if signature != last_signature:
                    last_signature = signature
                    stable_since = time.monotonic()
                elif signature and time.monotonic() - stable_since >= .4:
                    return True
                page.wait_for_timeout(100)
            return False
        except RuntimeError:
            raise
        except Exception:
            continue
    if not found_catalog:
        raise RuntimeError('无法读取当前教材的必修标记，已停止必修学习。')
    return False


def _target(node):
    return {'book_id':node.book_id, 'unit_id':node.unit_id, 'leaf_id':node.leaf_id}
