"""User-flow checks without paid model calls; real Textual widgets and Store."""
import copy
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from rich.console import Console
from textual.widgets import Button, Input, OptionList, Select, TextArea
import grill_ui as g
from grill_tui import ChoiceList, GrillApp, CUSTOM
import test_grill_ui


def plain(renderable):
    lines = Console(width=60, color_system=None).render_lines(renderable, pad=False)
    return '\n'.join(''.join(segment.text for segment in line) for line in lines)

CATALOG = {'ready': True, 'harnesses': {
    'codex': {'label': 'Codex', 'available': True, 'efforts': ['low', 'high'],
              'models': [{'id': 'test-model', 'label': 'Test', 'efforts': ['low', 'high'], 'default_effort': 'low'}]},
    'claude': {'label': 'Claude Code', 'available': True, 'efforts': ['low', 'high', 'max'],
               'models': [{'id': 'opus', 'label': 'opus', 'efforts': ['low', 'high', 'max'], 'default_effort': None}]}}}


class LocalAPI:
    def __init__(self, store):
        self.store = store
        self.offline = False

    def request(self, path, data=None):
        if self.offline:
            raise OSError('offline')
        qid = (data or {}).get('question_id')
        if path.startswith('/api/state'):
            return self.store.snapshot(path.partition('since=')[2] or None)
        if path == '/api/answer':
            self.store.answer(qid, data)
        elif path == '/api/draft':
            self.store.draft(qid, data['text'])
        elif path == '/api/reopen':
            self.store.reopen(qid, data.get('reason'))
        elif path == '/api/submit':
            return self.store.submit()
        elif path == '/api/catalog':
            return copy.deepcopy(CATALOG)
        elif path == '/api/runtime':
            self.store.set_runtime(data['runtime'], qid, data.get('restart') is True)
        elif path == '/api/chat':
            branch = self.store.state['branches'][qid]
            branch['messages'].extend([{'role':'user','text': data['message']},
                                       {'role':'assistant','text':'Отдельный ответ ' + qid}])
            if data.get('summarize'):
                branch['summary'] = 'Черновик ' + qid
            self.store.save()
        return {'ok':True}


class UITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fixture = test_grill_ui.RoundTests()
        self.fixture.setUp()
        self.store = self.fixture.store
        self.api = LocalAPI(self.store)
        for name in ('codex', 'claude'):
            test_grill_ui.fake_cli(self.fixture.root, name, 'pass\n')
        self.path = patch.dict(os.environ, {'PATH': str(self.fixture.root) + os.pathsep + os.environ['PATH']})
        self.path.start()

    def tearDown(self):
        self.path.stop()
        self.fixture.tearDown()

    async def test_many_choices_use_available_height(self):
        question = self.store.state['rounds'][0]['questions'][0]
        question['options'] = [
            {'id': f'option-{i}', 'label': f'Вариант {i}',
             'description': 'Описание варианта в отдельной строке.'}
            for i in range(10)
        ]
        question['recommended'] = ['option-0']
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(180, 70)) as pilot:
            await pilot.pause()
            choices = app.query_one('#choices', ChoiceList)
            question_scroll = app.query_one('#question-scroll')
            self.assertGreater(choices.size.height, 20)
            self.assertFalse(choices.show_vertical_scrollbar)
            self.assertFalse(question_scroll.show_vertical_scrollbar)
            self.assertLessEqual(choices.region.bottom, app.query_one('#answer-head').region.y)

            # Scroll only when the choices exceed the available viewport.
            await pilot.resize_terminal(180, 35)
            await pilot.pause()
            self.assertTrue(choices.show_vertical_scrollbar)
            self.assertTrue(question_scroll.show_vertical_scrollbar)
            await pilot.press('end')
            await pilot.pause()
            self.assertEqual(choices.highlighted, 9)
            self.assertTrue(choices.is_vertical_scroll_end)
            await pilot.press('enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q1']['selected'], ['option-9'])
            await pilot.press('f4', 'Д', 'а')
            await pilot.pause()
            answer = app.query_one('#answer', TextArea)
            self.assertEqual(answer.text, 'Да')
            self.assertLessEqual(answer.region.bottom, app.size.height)
            await pilot.resize_terminal(180, 70)
            await pilot.pause()
            self.assertFalse(choices.show_vertical_scrollbar)
            self.assertFalse(question_scroll.show_vertical_scrollbar)

    async def test_agent_picker_sets_new_chats_and_restarts_on_request(self):
        self.store.state['branches']['Q2'].update(thread_id='codex-thread', runtime=dict(self.store.state['runtime']),
                                                  messages=[{'role': 'user', 'text': 'Старый чат'}])
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            harness, model, effort = (app.query_one(f'#agent-{n}', Select) for n in ('harness', 'model', 'effort'))
            self.assertEqual((harness.value, model.value, effort.value), ('codex', 'test-model', 'high'))
            self.assertFalse(app.query_one('#agent-chat').display)
            await pilot.press('f5')
            await pilot.pause()
            self.assertIs(app.focused, harness)
            harness.value = 'claude'
            await pilot.pause()
            self.assertEqual((model.value, effort.value), ('opus', 'high'))
            self.assertEqual(self.store.state['runtime']['model'], 'opus')
            # A model newer than the catalog is typed in by hand.
            model.value = CUSTOM
            await pilot.pause()
            self.assertTrue(app.query_one('#agent-custom').display)
            self.assertEqual(self.store.state['runtime']['model'], 'opus')
            app.query_one('#agent-custom', Input).value = 'claude-future-9'
            effort.value = 'max'
            await pilot.pause()
            runtime = self.store.state['runtime']
            self.assertEqual((runtime['harness'], runtime['model'], runtime['effort']), ('claude', 'claude-future-9', 'max'))
            # A started chat keeps its agent until the owner restarts it.
            listing = app.query_one('#question-list')
            listing.focus()
            await pilot.press('down', 'enter')
            await pilot.pause()
            self.assertTrue(app.query_one('#agent-chat').display)
            self.assertIn('Codex · test-model · high', str(app.query_one('#agent-note').render()))
            self.assertEqual(harness.value, 'claude')
            self.assertEqual(self.store.state['branches']['Q2']['thread_id'], 'codex-thread')
            await pilot.click('#agent-restart')
            await pilot.pause()
            branch = self.store.state['branches']['Q2']
            self.assertEqual((branch['thread_id'], branch['messages']), (None, []))
            self.assertFalse(app.query_one('#agent-chat').display)

    async def test_round_clicks_multiline_chat_and_submit(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            # Mouse selects an option, keyboard edits multiline Russian text.
            await pilot.click('#choices', offset=(3, 0))
            await pilot.click('#answer')
            await pilot.press('П','р','и','в','е','т','shift+enter','М','и','р','ctrl+j','!')
            await pilot.pause()
            self.assertEqual(app.query_one('#answer', TextArea).text, 'Привет\nМир\n!')
            self.assertFalse(self.store.state['answers']['Q1']['confirmed'])
            app.query_one('#message', TextArea).load_text('Обсудим Q1')
            await pilot.pause()
            await pilot.click('#send')
            await pilot.pause()
            self.assertEqual(len(self.store.state['branches']['Q1']['messages']), 2)
            # The button confirms and moves on, like Enter; each question keeps its own chat.
            await pilot.click('#confirm')
            await pilot.pause()
            self.assertTrue(self.store.state['answers']['Q1']['confirmed'])
            self.assertEqual(self.store.state['answers']['Q1']['selected'], ['local'])
            self.assertEqual(app.q['id'], 'Q2')
            self.assertIs(app.focused, app.query_one('#choices'))
            self.assertEqual(app.query_one('#message', TextArea).text, '')
            app.query_one('#answer', TextArea).load_text('Название и заметку')
            await pilot.pause()
            await pilot.click('#confirm')
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q3')
            # An empty answer stays put and says why.
            await pilot.click('#confirm')
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q3')
            self.assertTrue(any('Выберите вариант' in str(n.message) for n in app._notifications))
            app.query_one('#answer', TextArea).load_text('Вернуться к трём статьям')
            await pilot.pause()
            await pilot.click('#confirm')
            await pilot.pause()
            self.assertIs(app.focused, app.query_one('#submit'))
            await pilot.click('#submit')
            await pilot.pause()
            result = g.read(g.read(self.fixture.root/'status.json')['result_file'])
            self.assertEqual(len(result['answers']), 3)
            self.assertNotIn('Отдельный ответ', str(result))
            self.assertNotIn('question', result['answers'][0])
            # Between rounds the center waits for the agent; the list keeps the sent questions.
            self.assertIsNone(app.qid)
            self.assertTrue(app.query_one('#waiting').display)
            self.assertFalse(app.query_one('#question-view').display)
            self.assertFalse(app.query_one('#discussion').display)
            self.assertIn('Агент готовит', str(app.query_one('#waiting').render()))
            self.assertTrue(app.query_one('#submit').disabled)
            self.assertIs(app.focused, app.query_one('#question-list'))
            self.assertFalse(app.query('#return'))
            self.assertTrue(any('Готово' in str(n.message) for n in app._notifications))

    async def test_f4_appends_and_f6_moves_to_chat_without_touching_answer(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            app.query_one('#answer', TextArea).load_text('Мой ')
            await pilot.press('f4', 'О', 'т', 'в', 'е', 'т')
            await pilot.press('f6', 'Ч', 'а', 'т')
            await pilot.pause()
            self.assertEqual(app.query_one('#answer', TextArea).text, 'Мой Ответ')
            self.assertEqual(app.query_one('#message', TextArea).text, 'Чат')
            await pilot.press('f5')
            await pilot.pause()
            self.assertIs(app.focused, app.query_one('#agent-harness', Select))
            await pilot.press('f6')
            await pilot.pause()
            self.assertIs(app.focused, app.query_one('#message', TextArea))

    async def test_enter_confirms_advances_and_sends_message(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await pilot.press('f4', 'enter')
            await pilot.pause()
            self.assertEqual((app.q['id'], self.store.state['answers']['Q1']['confirmed']), ('Q1', False))
            await pilot.press('Д', 'а', 'enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q1'], {'selected': [], 'text': 'Да', 'confirmed': True})
            self.assertEqual(app.q['id'], 'Q2')
            self.assertIs(app.focused, app.query_one('#choices'))
            # Enter marks the highlighted option; Enter on a marked one confirms.
            await pilot.press('enter', 'down', 'enter')
            await pilot.pause()
            self.assertEqual(app.state['answers']['Q2'], {'selected': ['title', 'note'], 'text': '', 'confirmed': False})
            self.assertEqual(app.q['id'], 'Q2')
            await pilot.press('enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q2'], {'selected': ['title', 'note'], 'text': '', 'confirmed': True})
            self.assertEqual(app.q['id'], 'Q3')
            self.assertIs(app.focused, app.query_one('#answer'))
            await pilot.press('shift+enter', 'О', 'К', 'enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q3'], {'selected': [], 'text': '\nОК', 'confirmed': True})
            self.assertIs(app.focused, app.query_one('#submit'))
            await pilot.press('f6', 'В', 'о', 'п', 'р', 'о', 'с', 'enter')
            await pilot.pause()
            messages = self.store.state['branches']['Q3']['messages']
            self.assertEqual(messages[0], {'role': 'user', 'text': 'Вопрос'})
            self.assertEqual(app.query_one('#message', TextArea).text, '')
            self.assertEqual(len(app.query('.msg')), 2)
            self.assertEqual(len(app.query('.msg-user')), 1)

    async def test_arrows_move_between_the_list_and_the_question(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            choices, answer = app.query_one('#choices', ChoiceList), app.query_one('#answer', TextArea)
            listing = app.query_one('#question-list', OptionList)
            self.assertIs(app.focused, choices)
            # ← from the options goes to the list; ↑↓ there show the question under the cursor.
            await pilot.press('left')
            await pilot.pause()
            self.assertEqual((app.focused, listing.highlighted), (listing, 1))
            await pilot.press('left', 'down')
            await pilot.pause()
            self.assertEqual((app.focused, app.q['id']), (listing, 'Q2'))
            # → returns to the question, where ↑↓ go through its options.
            await pilot.press('right', 'down', 'enter', 'right')
            await pilot.pause()
            self.assertIs(app.focused, choices)
            self.assertEqual(app.state['answers']['Q2']['selected'], ['note'])
            # In a text answer ← moves the cursor and leaves only from the very start.
            await pilot.press('left', 'down', 'right', 'О', 'К', 'left', 'left')
            await pilot.pause()
            self.assertEqual((app.focused, app.q['id']), (answer, 'Q3'))
            await pilot.press('left')
            await pilot.pause()
            self.assertIs(app.focused, listing)
            self.assertEqual(app.state['answers']['Q3']['text'], 'ОК')
            # Narrow, the two columns take turns on the screen.
            await pilot.resize_terminal(85, 32)
            await pilot.pause()
            await pilot.press('right')
            await pilot.pause()
            self.assertEqual((app.query_one('#questions').display, app.query_one('#center').display), (False, True))
            await pilot.press('left')
            await pilot.pause()
            self.assertEqual((app.query_one('#questions').display, app.query_one('#center').display), (True, False))
            self.assertIs(app.focused, listing)

    async def test_f2_and_f7_hide_panels_until_pressed_again(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await pilot.press('f2', 'f7')
            await pilot.pause()
            app.apply_layout()  # Any redraw must keep the owner's choice.
            self.assertFalse(app.query_one('#questions').display)
            self.assertFalse(app.query_one('#discussion').display)
            self.assertTrue(app.query_one('#center').display)
            await pilot.press('f6')
            await pilot.pause()
            self.assertTrue(app.query_one('#discussion').display)
            await pilot.press('f2')
            await pilot.pause()
            self.assertTrue(app.query_one('#questions').display)

    async def test_submit_types_notice_into_agent_pane(self):
        import grill_herdr
        for qid in self.store.state['answers']:
            self.store.answer(qid, {'selected': [], 'text': 'Ответ', 'confirmed': True})
        g.write(self.fixture.root/'herdr.json', {})
        for effect, expected in ((None, 'агент получил «Готово»'),
                                 (ValueError('Original agent terminal is gone'), 'Не удалось написать агенту')):
            self.store.state['submitted_rounds'] = []
            app = GrillApp(self.fixture.root, self.api)
            with patch.object(grill_herdr, 'notify_agent', side_effect=effect) as notify:
                async with app.run_test(size=(150, 45)) as pilot:
                    await pilot.pause()
                    await pilot.click('#submit')
                    await pilot.pause()
                    self.store.wait_notify()
                    await app.tick()
                    await pilot.pause()
                    self.assertEqual(notify.call_count, 1)
                    self.assertEqual(notify.call_args.args[0], self.fixture.root.resolve())
                    self.assertFalse(app.query('#return'))
                    self.assertIn(expected, app.submit_notice)
                    if effect is None:
                        self.assertIn(g.read(self.fixture.root/'status.json')['result_file'], app.submit_notice)
                    self.assertIs(app.focused, app.query_one('#question-list'))

    async def test_phone_width_bar_answers_the_round_by_taps(self):
        app = GrillApp(self.fixture.root, self.api)
        # A phone in a web terminal: about 50 columns, no F-keys.
        async with app.run_test(size=(50, 50)) as pilot:
            await pilot.pause()
            bar = lambda ident: app.query_one('#' + ident, Button)
            self.assertTrue(app.query_one('#phone-bar').display)
            self.assertFalse(app.query_one('Footer').display)
            self.assertFalse(app.query_one('#answer-hint').display)
            self.assertFalse(app.query_one('#confirm').display)
            self.assertEqual(str(bar('bar-action').label), 'Подтвердить ›')
            # Finger targets: three rows tall, framed.
            self.assertEqual(bar('bar-action').outer_size.height, 3)
            # An empty answer stays put and says why, as the confirm button does.
            await pilot.click('#bar-action')
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q1')
            self.assertTrue(any('Выберите вариант' in str(n.message) for n in app._notifications))
            await pilot.click('#choices', offset=(3, 0))
            await pilot.click('#bar-action')
            await pilot.pause()
            self.assertTrue(self.store.state['answers']['Q1']['confirmed'])
            self.assertEqual(app.q['id'], 'Q2')
            # The list and the chat open from the bar; the same button goes back.
            await pilot.click('#bar-questions')
            await pilot.pause()
            self.assertTrue(app.query_one('#questions').display)
            self.assertFalse(bar('bar-action').visible)
            self.assertEqual(str(bar('bar-questions').label), '‹ Назад')
            await pilot.click('#bar-questions')
            await pilot.pause()
            self.assertTrue(app.query_one('#center').display)
            places = [bar(i).region for i in ('bar-questions', 'bar-chat')]
            await pilot.click('#bar-chat')
            await pilot.pause()
            self.assertTrue(app.query_one('#discussion').display)
            # No confirm here, yet the buttons stay where the thumb left them.
            self.assertEqual([bar(i).region for i in ('bar-questions', 'bar-chat')], places)
            self.assertIs(app.focused, app.query_one('#message'))
            await pilot.click('#bar-chat')
            await pilot.pause()
            self.assertTrue(app.query_one('#center').display)
            for qid, text in (('Q2', 'Название'), ('Q3', 'Три статьи')):
                self.assertEqual(app.q['id'], qid)
                app.query_one('#answer', TextArea).load_text(text)
                await pilot.pause()
                await pilot.click('#bar-action')
                await pilot.pause()
            # Every answer confirmed: the same place sends the round.
            self.assertEqual(str(bar('bar-action').label), 'Отправить все ответы')
            await pilot.click('#bar-action')
            await pilot.pause()
            self.assertEqual(len(g.read(g.read(self.fixture.root/'status.json')['result_file'])['answers']), 3)
            self.assertFalse(bar('bar-action').visible)
            self.assertFalse(bar('bar-chat').display)
            # Back on a wide screen nothing of the phone stays.
            await pilot.resize_terminal(150, 45)
            await pilot.pause()
            self.assertFalse(app.query_one('#phone-bar').display)
            self.assertTrue(app.query_one('Footer').display)

    async def test_offline_recovery_switching_and_narrow_layout(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(85, 32)) as pilot:
            await pilot.pause()
            self.assertFalse(app.query_one('#discussion').display)
            self.api.offline = True
            app.query_one('#answer', TextArea).load_text('Несохранённый\nрусский текст')
            await pilot.pause()
            await app.tick()
            self.assertTrue(app.pending_file.exists())
            app.action_discussion()
            self.assertTrue(app.query_one('#discussion').display)
        self.api.offline = False
        restored = GrillApp(self.fixture.root, self.api)
        async with restored.run_test(size=(150,45)) as pilot:
            await pilot.pause()
            self.assertEqual(restored.query_one('#answer', TextArea).text, 'Несохранённый\nрусский текст')
            await restored.flush()
            self.assertEqual(self.store.state['answers']['Q1']['text'], 'Несохранённый\nрусский текст')
            await pilot.resize_terminal(75, 28)
            await pilot.pause()
            self.assertTrue(restored.query_one('#center').display)
            self.assertFalse(restored.query_one('#questions').display)
            self.assertFalse(restored.query_one('#discussion').display)

    async def test_arrows_and_enter_pick_single_option_and_recommendation_is_a_tag(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            choices = app.query_one('#choices', ChoiceList)
            self.assertIs(app.focused, choices)
            self.assertEqual(choices.recommended, ['local'])
            console = Console(width=80, color_system=None)
            first, second = (console.render_lines(choices.get_option_at_index(i).prompt, pad=False) for i in (0, 1))
            first, second = ([''.join(s.text for s in line) for line in rows] for rows in (first, second))
            self.assertIn('совет агента', first[0])
            # The stripe spans every line of the option; the gap is a separator outside it.
            self.assertTrue(all(line.endswith('▐') for line in first))
            self.assertTrue(first[-1].strip())
            self.assertTrue(choices.get_option_at_index(0)._divider)
            self.assertNotIn('▐', ''.join(second))
            self.assertEqual(choices.selected, [])  # Recommended, not chosen.
            self.assertFalse(choices.get_option_at_index(0).prompt.chosen)
            await pilot.press('down', 'enter')
            await pilot.pause()
            self.assertEqual((choices.selected, app.state['answers']['Q1']['confirmed']), (['sync'], False))
            await pilot.press('up', 'enter')
            await pilot.pause()
            self.assertEqual((choices.selected, app.state['answers']['Q1']['confirmed']), (['local'], False))
            self.assertEqual([choices.get_option_at_index(i).prompt.chosen for i in (0, 1)], [True, False])
            choices.focus()
            await pilot.press('enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q1'], {'selected': ['local'], 'text': '', 'confirmed': True})
            self.assertEqual(app.q['id'], 'Q2')

    async def test_single_selection_edit_unconfirms_and_summary_is_explicit(self):
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150,45)) as pilot:
            await pilot.pause()
            choices = app.query_one('#choices', ChoiceList)
            await pilot.click('#choices', offset=(3, 0))
            await pilot.press('down','space')
            await pilot.pause()
            self.assertEqual(choices.selected, ['sync'])
            await app.action_confirm()
            self.assertEqual(app.q['id'], 'Q2')
            app.show_question('Q1')
            app.query_one('#answer', TextArea).load_text('С оговоркой')
            await pilot.pause()
            self.assertFalse(app.state['answers']['Q1']['confirmed'])
            app.query_one('#message', TextArea).load_text('Помоги')
            await pilot.pause()
            await pilot.click('#send')
            await pilot.click('#summarize')
            await pilot.pause()
            self.assertEqual(app.query_one('#answer', TextArea).text, 'С оговоркой')
            await pilot.click('#insert')
            await pilot.pause()
            self.assertEqual(app.query_one('#answer', TextArea).text, 'С оговоркой\n\nЧерновик Q1')
            self.assertEqual(self.store.state['submitted_rounds'], [])

    async def test_next_round_arriving_during_notice_keeps_its_answer_focus(self):
        test_grill_ui.answer_all(self.store)
        app = GrillApp(self.fixture.root, self.api)
        def deliver(session, payload):
            doc = test_grill_ui.next_round()
            doc['questions'] = [dict(doc['questions'][0], mode='single',
                                     options=[{'id': 'yes', 'label': 'Yes'}], recommended=['yes'])]
            self.store.add_round(doc)
            return True
        self.store.notifier = deliver
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await pilot.click('#submit')
            self.store.wait_notify()
            await app.tick()
            await pilot.pause()
            self.assertEqual(app.qid, 'Q4')
            self.assertIs(app.focused, app.query_one('#choices'))
            await pilot.press('enter', 'enter')
            await pilot.pause()
            self.assertTrue(self.store.state['answers']['Q4']['confirmed'])

    async def test_choice_round_after_submit_accepts_enter_without_refocusing(self):
        test_grill_ui.answer_all(self.store)
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await pilot.click('#submit')
            await pilot.pause()
            self.assertIsNone(app.qid)
            doc = test_grill_ui.next_round()
            doc['questions'] = [dict(doc['questions'][0], mode='single',
                                     options=[{'id': 'yes', 'label': 'Yes'}], recommended=['yes'])]
            self.store.add_round(doc)
            await app.tick()
            await pilot.pause()
            self.assertIs(app.focused, app.query_one('#choices'))
            await pilot.press('enter', 'enter')
            await pilot.pause()
            self.assertEqual(self.store.state['answers']['Q4']['selected'], ['yes'])
            self.assertTrue(self.store.state['answers']['Q4']['confirmed'])

    async def test_next_round_joins_the_list_with_global_numbers(self):
        test_grill_ui.answer_all(self.store)
        self.store.submit()
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            self.assertIsNone(app.qid)  # Opened between rounds: the waiting screen.
            # The sent round stays unfolded until the next one comes.
            self.assertEqual(app.rows, [1, 'Q1', 'Q2', 'Q3', None])
            # The agent adds the next round to the live session; the tab follows by itself.
            self.store.add_round(test_grill_ui.next_round())
            await app.tick()
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q4')
            self.assertIs(app.focused, app.query_one('#answer'))
            listing = app.query_one('#question-list', OptionList)
            self.assertEqual(app.rows, [1, 2, 'Q4', 'Q5'])
            self.assertEqual(listing.highlighted, 2)
            self.assertIn('▸ Раунд 1 · отправлен', plain(listing.get_option_at_index(0).prompt))
            self.assertIn('▾ Раунд 2 · текущий', plain(listing.get_option_at_index(1).prompt))
            self.assertIn('○ 4. Вопрос Q4', plain(listing.get_option_at_index(2).prompt))
            meta = str(app.query_one('#question-meta').render())
            self.assertIn('Вопрос 4', meta)
            self.assertIn('Раунд 2', meta)
            # Enter stays within the open round: Q5 next, never a sent question.
            await pilot.press('Д', 'а', 'enter')
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q5')
            # Arrows reach the round headers; Enter unfolds one and lands on its first question.
            listing.focus()
            await pilot.press('up', 'up', 'up', 'enter')
            await pilot.pause()
            self.assertEqual(app.rows, [1, 'Q1', 'Q2', 'Q3', 2, 'Q4', 'Q5'])
            self.assertEqual((listing.highlighted, app.q['id']), (1, 'Q1'))
            self.assertIn('▾ Раунд 1', plain(listing.get_option_at_index(0).prompt))
            self.assertIn('✓ 2. Что сохранять', plain(listing.get_option_at_index(2).prompt))
            # Enter on an unfolded header folds the round and stays on it, through ticks too.
            await pilot.press('up', 'enter')
            await pilot.pause()
            await app.tick()
            self.assertEqual(app.rows, [1, 2, 'Q4', 'Q5'])
            self.assertEqual((listing.highlighted, app.q['id']), (0, 'Q1'))
            # A click on the header unfolds it the same way.
            await pilot.click('#question-list', offset=(4, 0))
            await pilot.pause()
            self.assertEqual(app.rows, [1, 'Q1', 'Q2', 'Q3', 2, 'Q4', 'Q5'])
            self.assertEqual(listing.highlighted, 1)

    async def test_sent_question_is_history_but_its_chat_goes_on(self):
        test_grill_ui.answer_all(self.store)
        self.store.answer('Q1', {'selected': ['local'], 'text': 'Локально', 'confirmed': True})
        self.store.submit()
        self.store.add_round(test_grill_ui.next_round())
        self.store.state['branches']['Q1']['summary'] = 'Черновик Q1'
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q4')
            listing = app.query_one('#question-list', OptionList)
            listing.focus()
            listing.highlighted = 0
            await pilot.press('enter')  # Unfold round 1: its first question shows.
            await pilot.pause()
            self.assertEqual(app.q['id'], 'Q1')
            self.assertIn('Раунд 1 · отправлен', str(app.query_one('#question-meta').render()))
            choices, answer = app.query_one('#choices', ChoiceList), app.query_one('#answer', TextArea)
            self.assertEqual((choices.selected, answer.text), (['local'], 'Локально'))
            self.assertTrue(choices.disabled and answer.read_only)
            self.assertFalse(app.query_one('#confirm').display)
            self.assertTrue(app.query_one('#reopen').display)
            self.assertTrue(app.query_one('#draft').display)
            self.assertFalse(app.query_one('#draft-buttons').display)  # Nothing goes into a sent answer.
            await pilot.press('f4', 'X', 'enter')
            await pilot.pause()
            self.assertEqual((app.q['id'], self.store.state['answers']['Q1']['text']), ('Q1', 'Локально'))
            await pilot.press('f6', 'Е', 'щ', 'ё', 'enter')
            await pilot.pause()
            self.assertEqual(self.store.state['branches']['Q1']['messages'][0], {'role': 'user', 'text': 'Ещё'})
            self.assertFalse(app.query_one('#summarize').disabled)

    async def test_reopen_request_goes_with_the_round_or_alone(self):
        test_grill_ui.answer_all(self.store)
        self.store.submit()
        self.store.add_round(test_grill_ui.next_round())
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            app.show_question('Q2')
            await pilot.pause()
            await pilot.click('#reopen')
            await pilot.pause()
            await pilot.pause()  # Focus moves after the form is laid out.
            self.assertIs(app.focused, app.query_one('#reopen-reason'))
            await pilot.press('enter')  # A request needs a reason.
            await pilot.pause()
            self.assertEqual(self.store.state['reopen'], {})
            await pilot.press('Н', 'у', 'ж', 'н', 'ы', ' ', 'т', 'е', 'г', 'и', 'enter')
            await pilot.pause()
            self.assertEqual(self.store.state['reopen'], {'Q2': 'Нужны теги'})
            self.assertIn('Нужны теги', str(app.query_one('#reopen-note').render()))
            self.assertIn('пересмотр 1', str(app.query_one('#progress').render()))
            listing = app.query_one('#question-list', OptionList)
            # Round 1 is folded under round 2, but its header shows the request.
            self.assertIn('Раунд 1 · отправлен ↺', plain(listing.get_option_at_index(0).prompt))
            app.unfolded.add(1)
            app.refresh_list()
            self.assertTrue(plain(listing.get_option_at_index(2).prompt).startswith('↺ 2.'))
            self.assertNotIn('↺', plain(listing.get_option_at_index(0).prompt))
            # Cancellable until it is sent.
            await pilot.click('#reopen-cancel')
            await pilot.pause()
            self.assertEqual(self.store.state['reopen'], {})
            # Asking again starts from the withdrawn reason.
            await pilot.click('#reopen')
            await pilot.pause()
            await pilot.pause()
            await pilot.press('end', '!', 'enter')
            await pilot.pause()
            test_grill_ui.answer_all(self.store)
            await app.tick()
            await pilot.click('#submit')
            await pilot.pause()
            result = g.read(g.read(self.fixture.root/'status.json')['result_file'])
            self.assertEqual((result['round_id'], [a['question_id'] for a in result['answers']]), ('r2', ['Q4', 'Q5']))
            self.assertEqual(result['reopen'], [{'question_id': 'Q2', 'number': 2, 'round_id': 'demo-r1', 'reason': 'Нужны теги!'}])
            # With no open round the same button sends the requests alone.
            submit = app.query_one('#submit', Button)
            self.assertTrue(submit.disabled)
            app.show_question('Q4')
            await pilot.pause()
            await pilot.click('#reopen')
            await pilot.pause()
            await pilot.press('Ф', 'а', 'к', 'т', 'enter')
            await pilot.pause()
            self.assertEqual((str(submit.label), submit.disabled), ('Отправить пересмотр', False))
            await pilot.click('#submit')
            await pilot.pause()
            alone = g.read(g.read(self.fixture.root/'status.json')['result_file'])
            self.assertEqual((alone['round_id'], alone['answers'], alone['reopen'][0]['question_id']), (None, [], 'Q4'))
            self.assertIsNone(app.qid)

    async def test_streamed_reply_grows_and_follows_only_from_the_end(self):
        branch = self.store.state['branches']['Q1']
        history = [{'role': ('user', 'assistant')[i % 2], 'text': f'Сообщение {i}\n' * 3} for i in range(12)]
        branch.update(thread_id='codex-thread', runtime=dict(self.store.state['runtime']), status='running',
                      started_at=time.time(), activity='ищет в интернете', messages=history, partial='Начало')
        app = GrillApp(self.fixture.root, self.api)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            scroll = app.query_one('#chat-scroll')
            streamed = app.partial_message
            self.assertIn('Начало', str(streamed.render()))
            status = str(app.query_one('#chat-status').render())
            self.assertIn('Codex отвечает', status)
            self.assertIn('ищет в интернете', status)
            self.assertTrue(scroll.is_vertical_scroll_end)
            branch['partial'] = 'Начало и продолжение\n' * 5
            self.store.touch()  # The server bumps the version with each streamed chunk.
            await app.tick()
            await pilot.pause()
            self.assertIs(app.partial_message, streamed)  # Updated in place, the history is not redrawn.
            self.assertIn('продолжение', str(streamed.render()))
            self.assertTrue(scroll.is_vertical_scroll_end)
            # The owner scrolled up to reread; the growing reply does not pull the view down.
            scroll.scroll_home(animate=False)
            await pilot.pause()
            branch['partial'] += 'ещё\n' * 5
            self.store.touch()
            await app.tick()
            await pilot.pause()
            await pilot.pause()  # Scrolling waits for the refresh after the update.
            self.assertEqual(scroll.scroll_y, 0)
            # Back at the end, the view follows again.
            scroll.scroll_end(animate=False)
            await pilot.pause()
            branch['partial'] += 'и ещё\n' * 5
            self.store.touch()
            await app.tick()
            await pilot.pause()
            await pilot.pause()
            self.assertTrue(scroll.is_vertical_scroll_end)
            # The final reply replaces the streamed one.
            branch['messages'].append({'role': 'assistant', 'text': 'Итог'})
            branch.update(partial='', status='idle', activity='', started_at=None)
            self.store.touch()
            await app.tick()
            await pilot.pause()
            self.assertIsNone(app.partial_message)
            texts = [str(m.render()) for m in scroll.query('.msg')]
            self.assertEqual(len(texts), 13)
            self.assertIn('Итог', texts[-1])
            self.assertTrue(scroll.is_vertical_scroll_end)
            self.assertEqual(str(app.query_one('#chat-status').render()), '')


if __name__ == '__main__':
    unittest.main()
