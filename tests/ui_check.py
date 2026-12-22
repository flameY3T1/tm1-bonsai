"""Click through the browser page (gui.html) with Playwright, on a temporary run file and
the test model of tests/fixture.py: fill source, target and tm1s.cfg, add every kind of
step through its dialog, run, read the result.

    python3 tests/ui_check.py [screenshot folder]

Runs without prlimit: chromium reserves far more address space. The GUI server,
which reads the model files, starts with the usual limit of 2 GB.
"""
import json
import os
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tm1files import model  # noqa: E402
import fixture  # noqa: E402

shots = sys.argv[1] if len(sys.argv) > 1 else None

with tempfile.TemporaryDirectory() as tmp:
    src = fixture.build(os.path.join(tmp, 'demo'))
    others = len(model.elements(src, 'Customer')) - len(model.kept(src, 'Customer', ['CR_DE_NORTH']))
    places, path_files = fixture.path_places(src)
    spec_path = os.path.join(tmp, 'run.json')
    # the test model runs in well under a second, faster than the page polls for progress:
    # the server's remove_feeders step waits 2.5 s, so the page has a run in progress to show
    slow = ("import sys, time; from tm1files import gui, model; f = model.remove_feeders; "
            "model.remove_feeders = lambda data, cube=None: (time.sleep(2.5), f(data, cube))[1]; gui.main()")
    srv = subprocess.Popen(['prlimit', '--as=2000000000', sys.executable, '-c', slow, spec_path, '8799'], cwd=ROOT,
                           stdout=subprocess.PIPE, text=True)
    link = srv.stdout.readline().split()[0]  # carries the start key
    errors = []

    def shot(page, name):
        if shots:
            page.screenshot(path=os.path.join(shots, name + '.png'), full_page=True)

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={'width': 1500, 'height': 1000})
            pg.on('console', lambda m: m.type == 'error' and errors.append(m.text))
            pg.on('pageerror', lambda e: errors.append(str(e)))
            pg.goto(link)
            pg.fill('#source', src)
            pg.fill('#target', 'out/demo_dev/data')
            pg.fill('#paths', r'D:\TM1Data\prod=D:\TM1Data\dev')  # before the box is ticked: paths work without cfg
            assert pg.evaluate('readForm(), spec.paths && !spec.cfg'), 'paths must survive without cfg'
            pg.check('#cfgon')
            for k, v in dict(ServerName='demo_dev', PortNumber='12011', HTTPPortNumber='8026',
                             DataBaseDirectory=r'C:\TM1\demo_dev\data', LoggingDirectory=r'C:\TM1\demo_dev\logs').items():
                pg.fill('#cfg-' + k, v)
            pg.fill('#cfgextra', 'AuditLogOn=F')
            pg.check('#rewrite')
            assert pg.evaluate('readForm(), [spec.cfg.PortNumber, spec.cfg.HTTPPortNumber]') == [12011, 8026], 'ports as numbers, as in a hand-written run file'
            pg.click('#save')
            pg.wait_for_selector('#dims tr[data-dim="Customer"]', timeout=60000)
            shot(pg, '1-model')
            assert pg.evaluate('document.fonts.ready.then(() => [...document.fonts].some(f => f.status === "loaded"))'), 'heading font not served'
            # search and sort the model tables
            pg.fill('#tq', 'measure')
            names = pg.eval_on_selector_all('#dims tbody tr[data-dim]', 'rs => rs.map(r => r.dataset.dim)')
            assert names and all('Measure' in n for n in names), names
            pg.fill('#tq', '')
            pg.click('button[data-tab=cubes]')
            pg.click('#cubes th[data-key=cells]')
            first = pg.eval_on_selector_all('#cubes tbody tr', 'rs => rs.slice(0, 2).map(r => r.cells[0].textContent)')
            assert first == ['Sales', 'Terms'], first
            pg.click('#cubes th[data-key=name]')
            first = pg.text_content('#cubes tbody tr td')
            assert first == min(pg.eval_on_selector_all('#cubes tbody tr', 'rs => rs.map(r => r.cells[0].textContent)'), key=str.lower), first
            pg.click('button[data-tab=dims]')
            pg.click('#dims tr[data-dim="Customer"]')
            pg.wait_for_selector('#elements tbody tr')
            pg.fill('#pattern', 'c_at_*')  # wildcard as in TM1 subsets, case does not matter
            pg.wait_for_function(f"document.querySelector('#match').textContent.startsWith('{len(fixture.CUSTOMERS_AT)} of')")
            pg.click('#act-delete')
            pg.wait_for_selector('#dlg-delete[open]')
            pg.click('#dlg-delete button[value=ok]')
            pg.fill('#pattern', 'C_*')  # right after the dialog: the step must keep c_at_*
            pg.click('#act-anon')
            pg.wait_for_selector('#dlg-anon[open]')
            pg.fill('#anon-pattern', 'CUST_{n:04d}')
            assert 'shuffled by seed' in pg.text_content('#anon-preview'), pg.text_content('#anon-preview')
            pg.uncheck('#anon-mix')
            assert pg.text_content('#anon-preview').startswith('C_DE_0001  →  CUST_0001'), pg.text_content('#anon-preview')
            pg.check('#anon-mix')
            shot(pg, '2-anonymize')
            assert 'consolidations' not in pg.text_content('#anon-warn')  # C_* hits only leaves
            pg.click('#dlg-anon button[value=ok]')
            pg.click('#act-rename')
            pg.wait_for_selector('#dlg-rename[open]')
            pg.fill('#ren-map', 'C_DE_0050 = CUST_DEMO')  # the dialog adds a step, removed again: anonymize renames C_DE_0050 too
            pg.click('#dlg-rename button[value=ok]')
            pg.click('#steps li:last-child button[data-del]')
            pg.click('#add-clients')
            pg.wait_for_selector('#dlg-clients[open]')
            pg.wait_for_function("document.querySelector('#cl-preview').textContent.includes('kept: Admin')")
            # a new step keeps the administrators and deletes all others; one more is kept
            assert pg.eval_on_selector_all('#cl-list select', 'xs => xs.filter(x => x.value === "delete").length') == len(fixture.USERS)
            pg.select_option('#cl-list select >> nth=1', 'keep')
            pg.wait_for_function(f"document.querySelector('#cl-preview').textContent.includes('deleted: {len(fixture.USERS) - 1} of')")
            pg.check('#cl-boxes')
            shot(pg, '4-users')
            pg.click('#dlg-clients button[value=ok]')
            pg.wait_for_selector('#dlg-clients:not([open])', state='attached')
            pg.click('#dims tr[data-dim="CostCenter"]')
            pg.wait_for_function("document.querySelector('#dimname').textContent.includes('CostCenter') && !document.querySelector('#act-attr').disabled")
            pg.wait_for_selector('#act-tree', state='hidden')  # no other hierarchy
            pg.click('#act-attr')
            pg.wait_for_selector('#dlg-attr[open]')
            pg.select_option('#attr-name', 'Manager')
            pg.click('#dlg-attr button[value=ok]')
            # forced delete: the dialog warns about rules and sets force; the step is removed again
            pg.click('#dims tr[data-dim="Account"]')
            pg.wait_for_function("document.querySelector('#dimname').textContent.includes('Account')")
            pg.fill('#pattern', '1800')  # no wildcard: names containing it
            pg.wait_for_function("document.querySelector('#match').textContent.startsWith('1 of')")
            pg.click('#act-delete')
            pg.wait_for_selector('#dlg-delete[open]')
            assert 'rules' in pg.text_content('#del-warn'), pg.text_content('#del-warn')
            pg.check('#del-force')
            assert pg.is_checked('#del-dimonly'), 'dim_only is on for a new step'
            pg.click('#dlg-delete button[value=ok]')
            pg.wait_for_timeout(200)
            forced = pg.evaluate('spec.steps[spec.steps.length - 1]')
            assert forced == {'step': 'delete_elements', 'dimension': 'Account', 'match': '(?i).*1800.*', 'force': True, 'dim_only': True}, forced
            assert 'dimension only' in pg.text_content('#steps li:last-child'), pg.text_content('#steps li:last-child')
            pg.click('#steps li:last-child button[data-del]')
            pg.click('button[data-tab=cubes]')
            pg.click('#cubes button[data-cube="Sales"]')
            pg.wait_for_selector('#dlg-cells[open]')
            pg.click('#cells-mode button[data-mode=rand]')
            assert pg.is_visible('#cells-spread') and not pg.is_visible('#cells-where')  # whole cube, no filter
            pg.fill('#cells-spread', '0.25')
            assert 'between 0.75 and 1.25' in pg.text_content('#cells-spread-info'), pg.text_content('#cells-spread-info')
            pg.fill('#cells-spread', '0.3')
            pg.click('#dlg-cells button[value=ok]')
            pg.click('#cubes button[data-cube="Sales"]')
            pg.wait_for_selector('#dlg-cells[open]')
            pg.click('#cells-mode button[data-mode=part]')
            # one input per dimension of the cube; empty ones mean all elements
            pg.fill('#cells-where input[data-dim="Period"]', 'Y2024')
            # or tick them in the picker: search, tick, the input gets them in dimension order
            pg.click('#cells-where button[data-pick="Version"]')
            pg.wait_for_selector('#dlg-pick[open]')
            pg.fill('#pick-q', 'fc_cur')
            assert pg.locator('#pick-list input[type=checkbox]').count() == 1, pg.text_content('#pick-list')
            pg.check('#pick-list input[data-n="FC_CURRENT"]')
            pg.fill('#pick-q', '')
            pg.check('#pick-list input[data-n="PLAN"]')
            assert pg.text_content('#pick-count') == '2 ticked'
            pg.click('#dlg-pick button[value=ok]')
            pg.wait_for_function('document.querySelector(\'#cells-where input[data-dim="Version"]\').value !== ""')
            got = pg.input_value('#cells-where input[data-dim="Version"]')
            assert sorted(got.split(', ')) == ['FC_CURRENT', 'PLAN'] and pg.is_visible('#dlg-cells'), (got, pg.is_visible('#dlg-cells'), pg.is_visible('#dlg-pick'))
            pg.fill('#cells-where input[data-dim="Version"]', 'PLAN, FC_CURRENT')
            pg.click('#dlg-cells button[value=ok]')
            pg.click('#cubes button[data-cube="Terms"]')
            pg.wait_for_selector('#dlg-cells[open]')
            # empty cube: no filter, no seed and spread, no force
            assert not any(pg.is_visible(x) for x in ('#cells-where', '#cells-spread', '#cells-seed', '#cells-force'))
            pg.click('#dlg-cells button[value=ok]')
            pg.click('#add-feeders')
            pg.click('#steps button[data-up="7"]')
            # move down and back, remove and undo: the order stays
            order = pg.evaluate('spec.steps.map(s => s.step)')
            pg.click('#steps button[data-down="0"]')
            assert pg.evaluate('spec.steps.map(s => s.step)')[:2] == order[1::-1]
            pg.click('#steps button[data-up="1"]')
            pg.click('#steps button[data-del="2"]')
            pg.click('#toast button')
            assert pg.evaluate('spec.steps.map(s => s.step)') == order, pg.evaluate('spec.steps.map(s => s.step)')
            # section 1 folds to one line once the model is read
            assert pg.is_hidden('#s1body') and 'demo_dev' in pg.text_content('#s1sum'), pg.text_content('#s1sum')
            pg.click('#cubes button[data-cube="zz_scratch"]')
            pg.wait_for_selector('#dlg-cells[open]')
            pg.click('#cells-mode button[data-mode=drop]')
            assert pg.is_visible('#cells-force') and not pg.is_visible('#cells-where') and not pg.is_visible('#cells-spread')
            pg.click('#dlg-cells button[value=ok]')
            # control cubes: hidden until asked for; no random numbers, no deleting the cube
            assert pg.locator('#cubes button[data-cube="}CubeProperties"]').count() == 0
            pg.check('#ctlcubes')
            pg.click('#cubes button[data-cube="}CubeProperties"]')
            pg.wait_for_selector('#dlg-cells[open]')
            assert pg.is_disabled('#cells-mode [data-mode=rand]') and pg.is_disabled('#cells-mode [data-mode=drop]')
            assert 'control cube' in pg.text_content('#cells-help')
            pg.click('#dlg-cells button[value=cancel]')
            # a step that cannot work is marked at once, before any run (FC1 is no version)
            pg.evaluate("spec.steps.push({step: 'delete_cells', cube: 'Sales', where: {Version: ['FC1']}}); drawSteps(); persist();")
            pg.wait_for_selector('#steps li.has-error .issue.error')
            assert 'FC1' in pg.text_content('#steps li.has-error') and 'would fail' in pg.text_content('#checkmsg'), pg.text_content('#checkmsg')
            shot(pg, '2a-check')
            pg.click('#steps li:last-child button[data-del]')
            pg.wait_for_function("!document.querySelector('#steps li.has-error') && !document.querySelector('#checkmsg').textContent")
            # feeders of one cube, and of all cubes by the button; both removed again
            pg.click('#cubes button[data-cube="Sales"]')
            pg.wait_for_selector('#dlg-cells[open]')
            pg.click('#cells-mode button[data-mode=feed]')
            pg.click('#dlg-cells button[value=ok]')
            pg.click('#add-feeders')
            assert pg.evaluate('spec.steps.slice(-2)') == [{'step': 'remove_feeders', 'cube': 'Sales'}, {'step': 'remove_feeders'}], pg.evaluate('spec.steps.slice(-2)')
            assert 'Remove feeders · Sales' in pg.text_content('#steps li:nth-last-child(2)')
            pg.click('#steps li:last-child button[data-del]')
            pg.click('#steps li:last-child button[data-del]')
            # keep one year: the dimensions named after periods, the newest year
            n = pg.evaluate('spec.steps.length')
            pg.click('#add-year')
            pg.wait_for_selector('#dlg-year[open]')
            shot(pg, '5-year')
            assert pg.input_value('#yr-year') == '2025' and pg.is_checked('#yr-list input[data-dim="Period"]'), pg.text_content('#yr-list')
            pg.click('#dlg-year button[value=ok]')
            pg.wait_for_function(f'spec.steps.length === {n + 1}')
            assert pg.evaluate('spec.steps[spec.steps.length - 1]') == {'step': 'keep_elements', 'dimension': 'Period', 'year': '2025', 'dim_only': True}
            assert 'year 2025' in pg.text_content('#steps li:last-child')
            # a click on the step opens the same dialog with its choices, only its dimension; ok replaces the step
            pg.click('#steps li:last-child')
            pg.wait_for_selector('#dlg-year[open]')
            assert pg.input_value('#yr-year') == '2025' and pg.is_checked('#yr-dimonly') and not pg.is_checked('#yr-force'), 'choices of the step'
            assert pg.eval_on_selector_all('#yr-list input', 'xs => xs.map(x => x.dataset.dim)') == ['Period']
            pg.uncheck('#yr-dimonly')
            pg.click('#dlg-year button[value=ok]')
            pg.wait_for_function(f'!spec.steps[{n}].dim_only')
            assert pg.evaluate('spec.steps.slice(%d)' % n) == [{'step': 'keep_elements', 'dimension': 'Period', 'year': '2025'}], pg.evaluate('spec.steps')
            pg.click('#steps li:last-child button[data-del]')
            pg.wait_for_function(f'spec.steps.length === {n}')
            # delete and rename right in the element list
            pg.click('button[data-tab=dims]')
            pg.click('#dims tr[data-dim="Customer"]')
            pg.fill('#pattern', 're:C_DE_000[1-3]')  # a regular expression as it is
            pg.wait_for_function("document.querySelector('#match').textContent.startsWith('3 of')")
            pg.check('#elements input.delbox[data-name="C_DE_0001"]')
            pg.fill('#elements input.ren[data-name="C_DE_0002"]', 'NEW_2')
            pg.fill('#elements input.ren[data-name="C_DE_0003"]', 'C_DE_0004')
            pg.press('#elements input.ren[data-name="C_DE_0003"]', 'Tab')
            assert '2 new names' in pg.text_content('#pending') and pg.text_content('#act-delete') == 'Delete 1 ticked …', (pg.text_content('#pending'), pg.text_content('#act-delete'))
            pg.locator('#elsec').screenshot(path=os.path.join(shots, '2b-list.png')) if shots else None
            pg.click('#pend-ren')
            assert 'already exist' in pg.text_content('#error'), pg.text_content('#error')  # C_DE_0004 is taken
            pg.fill('#elements input.ren[data-name="C_DE_0003"]', '')
            pg.press('#elements input.ren[data-name="C_DE_0003"]', 'Tab')
            pg.click('#pend-ren')
            pg.click('#act-delete')
            pg.wait_for_selector('#dlg-delete[open]')
            assert 'C_DE_0001' == pg.text_content('#del-preview'), pg.text_content('#del-preview')
            pg.click('#dlg-delete button[value=ok]')
            pg.wait_for_function('spec.steps.length === 11')
            assert pg.evaluate('spec.steps.slice(9)') == [{'step': 'rename_elements', 'dimension': 'Customer', 'mapping': {'C_DE_0002': 'NEW_2'}},
                                                         {'step': 'delete_elements', 'dimension': 'Customer', 'names': ['C_DE_0001'], 'dim_only': True}], pg.evaluate('spec.steps.slice(9)')
            assert pg.is_hidden('#pending')
            pg.click('#steps li[data-i="10"] .what')  # a step by names reopens the delete dialog
            pg.wait_for_selector('#dlg-delete[open]')
            pg.click('#dlg-delete button[value=cancel]')
            # keep only one region: it, its customers and the totals above stay, all others go
            pg.fill('#pattern', 'CR_DE_')
            pg.wait_for_selector('#elements input.delbox[data-name="CR_DE_NORTH"]')
            pg.check('#elements input.delbox[data-name="CR_DE_NORTH"]')
            pg.click('#act-keep')
            pg.wait_for_selector('#dlg-delete[open]')
            assert pg.text_content('#del-title') == 'Keep only these elements' and f'other {others} elements' in pg.text_content('#del-info'), pg.text_content('#del-info')
            pg.click('#dlg-delete button[value=ok]')
            pg.wait_for_function('spec.steps.length === 12')
            assert pg.evaluate('spec.steps[11]') == {'step': 'keep_elements', 'dimension': 'Customer', 'names': ['CR_DE_NORTH'], 'dim_only': True}, pg.evaluate('spec.steps[11]')
            # a click on a consolidation shows what is below it; ticks there are ticks in the list
            pg.fill('#pattern', 'CR_DE')
            pg.click('#elements button[data-below="CR_DE"]')
            pg.wait_for_selector('#dlg-tree[open]')
            assert pg.locator('#tree tr').count() == 3, pg.text_content('#tree')
            pg.click('#tree button[data-open="CR_DE_NORTH"]')
            pg.wait_for_function("document.querySelectorAll('#tree tr').length === 33")
            pg.locator('#dlg-tree').screenshot(path=os.path.join(shots, '2c-tree.png')) if shots else None
            pg.check('#tree input.delbox[data-name="C_DE_0005"]')
            pg.click('#tree button[data-open="CR_DE_NORTH"]')
            assert pg.locator('#tree tr').count() == 3
            pg.click('#dlg-tree button[value=ok]')
            pg.wait_for_function("document.querySelector('#act-delete').textContent === 'Delete 1 ticked …'")
            pg.click('#act-tree')  # the whole dimension, then another hierarchy from its top
            pg.wait_for_selector('#dlg-tree[open]')
            assert pg.text_content('#tree tr:first-child') .find('Total_Customers') >= 0, pg.text_content('#tree')
            pg.select_option('#tree-hier', 'KAM')
            pg.wait_for_function("document.querySelector('#tree').textContent.includes('KAM_') && !document.querySelector('#tree').textContent.includes('Total_Customers')")
            pg.click('#tree button[data-open="KAM_ALL"]')
            pg.check('#tree input.delbox[data-name="KAM_01"]')  # only hierarchy KAM has it
            pg.click('#dlg-tree button[value=ok]')
            pg.wait_for_function("document.querySelector('#act-keep').textContent === 'Keep only 2 ticked …'")
            pg.click('#act-keep')
            assert 'only another hierarchy has KAM_01' in pg.text_content('#error'), pg.text_content('#error')
            pg.click('#act-delete')  # deleting it is fine
            pg.wait_for_selector('#dlg-delete[open]')
            assert 'KAM_01' in pg.text_content('#del-preview'), pg.text_content('#del-preview')
            pg.click('#dlg-delete button[value=cancel]')
            pg.click('#act-untick')
            pg.fill('#pattern', 'CR_DE_')
            pg.wait_for_function("document.querySelector('#act-anon').textContent === 'Anonymize 3 matching …'")
            # anonymize acts on the ticked names too, and the filter again once nothing is ticked
            assert pg.text_content('#act-anon') == 'Anonymize 3 matching …', pg.text_content('#act-anon')
            pg.check('#elements input.delbox[data-name="CR_DE_NORTH"]')
            pg.click('#act-anon')
            pg.wait_for_selector('#dlg-anon[open]')
            assert pg.text_content('#anon-info').startswith('1 elements'), pg.text_content('#anon-info')
            pg.click('#dlg-anon button[value=ok]')
            pg.wait_for_function('spec.steps.length === 13')
            assert pg.evaluate('spec.steps[12].names') == ['CR_DE_NORTH'] and pg.evaluate("spec.steps[12].match === undefined")
            assert pg.text_content('#act-anon') == 'Anonymize 3 matching …', pg.text_content('#act-anon')
            pg.click('#steps li:last-child button[data-del]')
            pg.click('#steps li:last-child button[data-del]')
            for _ in range(2):
                pg.click('#steps li:last-child button[data-del]')
            pg.wait_for_function('spec.steps.length === 9')
            # click on a step: its dialog opens filled, OK replaces it in place
            pg.click('#steps li[data-i="5"] .what')
            pg.wait_for_selector('#dlg-cells[open]')
            got = [pg.input_value(f'#cells-where input[data-dim="{d}"]') for d in ('Period', 'Version', 'Customer')]
            assert got == ['Y2024', 'PLAN, FC_CURRENT', ''] and pg.is_visible('#cells-filter'), got
            pg.click('#dlg-cells button[value=cancel]')
            pg.click('#steps li[data-i="4"] .what')
            pg.wait_for_selector('#dlg-cells[open]')
            assert pg.input_value('#cells-seed') == 'dev'
            pg.fill('#cells-spread', '0.2')
            pg.click('#dlg-cells button[value=ok]')
            pg.click('#steps li[data-i="1"] .what')
            pg.wait_for_selector('#dlg-anon[open]')
            assert pg.input_value('#anon-pattern') == 'CUST_{n:04d}', pg.input_value('#anon-pattern')
            pg.click('#dlg-anon button[value=ok]')
            n = pg.evaluate('spec.steps.length')
            assert n == 9 and pg.evaluate('spec.steps[4].spread') == 0.2 and pg.evaluate('spec.steps[1].match') == '(?i)C_.*' and pg.input_value('#pattern') == 'C_*', pg.evaluate('spec.steps')
            pg.set_viewport_size({'width': 1366, 'height': 768})  # a laptop: progress and result must not hide below the fold
            visible = "(s => { const r = document.querySelector(s).getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight - 20; })"
            pg.evaluate("document.querySelector('.col.side').scrollTop = 0, scrollTo(0, 0)")  # as after reading the steps from the top
            pg.click('#run')
            # live progress while the run is busy
            pg.wait_for_function("(document.querySelector('#progress') || {}).textContent?.includes(' s · ')", timeout=10000)
            progress = pg.text_content('#progress')
            assert 'copying' in progress or ' of 9: ' in progress, progress
            assert pg.evaluate(visible + "('#progress')"), 'progress below the fold'
            shot(pg, '3a-progress')
            pg.wait_for_selector('#result .note.good, #result .note.bad', timeout=240000)
            pg.wait_for_timeout(500)
            result = pg.text_content('#result')
            assert pg.evaluate(visible + "('#result .note')"), 'result below the fold'
            shot(pg, '3-run')
            pg.set_viewport_size({'width': 1500, 'height': 1000})
            # second view: compare the source with the dev environment just built
            pg.click('#v-cmp')
            pg.click('#cmp-fill')
            assert pg.input_value('#cmp-b') == 'out/demo_dev/data', pg.input_value('#cmp-b')
            pg.click('#cmp-go')
            pg.wait_for_selector('#cmp-out:not([hidden])', timeout=120000)
            assert 'Done in' in pg.text_content('#cmp-progress'), pg.text_content('#cmp-progress')
            assert 'cubes differ' in pg.text_content('#cmp-kpis') and not pg.is_visible('#build'), pg.text_content('#cmp-kpis')
            pg.click('#cmp-table tr:has(td:text-is("Customer"))')
            # A: every C_ leaf, deleted or renamed; B: the German ones under their new names
            a_only, b_only = len(fixture.CUSTOMERS_DE) + len(fixture.CUSTOMERS_AT), len(fixture.CUSTOMERS_DE)
            assert f'{b_only} new' in pg.text_content('#cmp-detail .summary') and f'{a_only} deleted' in pg.text_content('#cmp-detail .summary'), pg.text_content('#cmp-detail')
            # tree first: the changed branches, a deleted customer under its old parent
            assert 'C_DE_0001' in pg.text_content('#cmp-tree') and pg.locator('#cmp-tree .lost').count() > 0, pg.text_content('#cmp-detail')
            shot(pg, '4-compare-tree')
            pg.click('#cmp-detail button[data-dv=list]')
            assert pg.locator('#cmp-detail tbody tr').count() > 0 and 'Parents only in A' in pg.text_content('#cmp-detail thead'), pg.text_content('#cmp-detail')
            shot(pg, '4-compare-dims')
            pg.click('#cmp-detail button[data-dv=tree]')
            pg.click('#cmp-tabs button[data-ct=cubes]')
            pg.click('#cmp-table tr:has(td:text-is("Sales"))')
            assert pg.locator('#cmp-detail tbody tr').count() > 0 and 'Customer' in pg.locator('#cmp-detail thead').last.text_content(), pg.text_content('#cmp-detail')
            assert 'Totals by SalesMeasure' in pg.text_content('#cmp-detail') and 'Where the differences are' in pg.text_content('#cmp-detail'), pg.text_content('#cmp-detail')
            shot(pg, '4-compare-cubes')
            # texts by kind: a process by its sections, a chore by its fields
            pg.click('#cmp-tabs button[data-ct=process]')
            pg.click('#cmp-table tbody tr:first-child')
            assert pg.locator('#cmp-detail pre .d-add').count() > 0 and any(s in pg.text_content('#cmp-detail') for s in ('Prolog', 'Data', 'Epilog', 'Settings')), pg.text_content('#cmp-detail')
            shot(pg, '4-compare-texts')
            pg.click('#cmp-tabs button[data-ct=chore]')
            pg.click('#cmp-table tbody tr:first-child')
            assert 'Active' in pg.text_content('#cmp-detail'), pg.text_content('#cmp-detail')
            assert not errors, errors
            b.close()
    finally:
        srv.terminate()
    spec = json.load(open(spec_path))
    steps = [s['step'] for s in spec['steps']]
    assert steps == ['delete_elements', 'anonymize_elements', 'delete_clients', 'anonymize_attribute', 'randomize_cube',
                     'delete_cells', 'remove_feeders', 'delete_cells', 'delete_cube'], steps
    assert spec['steps'][8] == {'step': 'delete_cube', 'cube': 'zz_scratch'}, spec['steps'][8]
    assert spec['steps'][0]['match'] == '(?i)c_at_.*' and spec['cfg']['AuditLogOn'] == 'F' and spec['rewrite_paths'] is True, spec
    assert spec['paths'] == {r'D:\TM1Data\prod': r'D:\TM1Data\dev'}, spec['paths']
    assert spec['steps'][2] == {'step': 'delete_clients', 'keep': ['Admin', fixture.USERS[0]], 'sandboxes': False}, spec['steps'][2]
    assert spec['steps'][1]['seed'] == 'dev' and spec['steps'][3]['attribute'] == 'Manager', spec['steps'][1:4]
    assert spec['steps'][5]['where'] == {'Period': ['Y2024'], 'Version': ['PLAN', 'FC_CURRENT']}, spec['steps'][5]
    assert 'Done in' in result and 'Residue search' in result and f'Paths rewritten: {places} places in {path_files} files' in result and "name the source's folder" not in result and 'Before' in result and 'changed nothing' in result and 'step 6' in result, result
    assert os.path.exists(os.path.join(tmp, 'out', 'demo_dev', 'tm1s.cfg'))
    assert not errors, errors
    print(f'ok: page built a run of {len(steps)} steps through its dialogs and ran it, no browser errors')
