import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import thermal_gui as gui
from PyQt5.QtCore import Qt, QItemSelectionModel
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QLineEdit, QPushButton


class ChannelEditingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gui.configure_qt_plugins()
        cls.app = gui.QApplication.instance() or gui.QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = Path(self.directory.name) / 'configs' / 'test.json'
        self.config_path.parent.mkdir()
        self.config_path.write_text(json.dumps({
            'project_excel': 'unused.xlsx',
            'conditions': [{'id': 'existing', 'name': '原工况'}],
        }), encoding='utf-8')
        with patch.object(gui, 'get_base_dir', return_value=self.directory.name):
            self.window = gui.ThermalApp()
        self.window.show()
        QTest.qWait(50)
        self.addCleanup(self.window.close)

    def test_generate_only_checked_public_photo(self):
        window = self.window
        window.current_project_excel = str(self.config_path.with_suffix('.xlsx'))
        Path(window.current_project_excel).touch()
        window.set_condition_rows([{'name': '原工况', 'enabled': False, 'csv': '旧.csv',
                                    'status': '已插入'}, {'name': '未配置', 'enabled': True}])
        window.apply_channel_config([])
        window.insert_fixed_img_row('旧图.png', False)
        window.insert_fixed_img_row('测点.png', True, '已插入', 'photo')
        conditions = window.collect_conditions()
        with patch.object(gui, 'WorkerThread') as worker, patch.object(gui, 'QMessageBox') as box, \
                patch.object(window, 'open_current_excel'):
            window.btn_run.click()
            box.warning.assert_not_called()
            box.question.assert_not_called()
            worker.return_value.start.assert_called_once()
            self.assertEqual(worker.call_args.args[1:4],
                             ([], [{'id': 'photo', 'path': '测点.png'}], []))
            worker.return_value.isRunning.return_value = False
            window.on_process_finished()
            window.on_project_changed()
            saved = window.collect_project_config()
            self.assertEqual(saved['conditions'], conditions)
            self.assertEqual([(i['enabled'], i['status']) for i in saved['fixed_images']],
                             [(False, '待插入'), (False, '已插入')])
            window.btn_run.click()
            self.assertIn('公共图片', box.warning.call_args.args[-1])
            worker.assert_called_once()

    def test_mixed_measurement_picker_and_reopen(self):
        paths = ['原始.csv', '充电.xlsx', '放电.xls']
        self.window.set_condition_rows([{'id': str(i), 'name': path}
                                        for i, path in enumerate(paths)])
        table = self.window.table_conds
        self.assertEqual(table.horizontalHeaderItem(3).text(), '测温文件')
        for row, path in enumerate(paths):
            with patch.object(gui.QFileDialog, 'getOpenFileName', return_value=(path, '')) as pick:
                table.cellWidget(row, 3).findChild(QPushButton).click()
                self.assertIn('*.csv *.xlsx *.xls', pick.call_args.args[-1])
        self.window.save_project_config()
        self.window.set_condition_rows([])
        self.window.on_project_changed()
        self.assertEqual([c['csv'] for c in self.window.collect_conditions()], paths)

    def click_and_type(self, table, row, column, text):
        item = table.item(row, column)
        table.scrollToItem(item)
        point = table.visualItemRect(item).center()
        target = table.viewport().childAt(point) or table.viewport()
        QTest.mouseClick(target, Qt.LeftButton,
                         pos=target.mapFrom(table.viewport(), point))
        QTest.qWait(50)
        # The editor must exist BEFORE the first IME event. Sending directly
        # to an unedited Qt5 table with embedded widgets crashes on Windows IME.
        editor = table.focusWidget()
        self.assertIsInstance(editor, QLineEdit)
        editor.selectAll()
        self.app.sendEvent(editor, QInputMethodEvent('pinyin', []))
        event = QInputMethodEvent()
        event.setCommitString(text)
        self.app.sendEvent(editor, event)
        QTest.keyClick(editor, Qt.Key_Tab)
        self.assertEqual(item.text(), text)

    def test_single_click_chinese_name_limit_and_save_reload(self):
        table = self.window.table_channels
        for row in (0, 19, 20, 39, 40, 50, 59):
            self.click_and_type(table, row, 1, f'电芯NTC{row}')
            self.click_and_type(table, row, 2, '65.5')
        saved = self.window.save_project_config()
        self.window.on_project_changed()
        self.assertEqual(self.window.collect_project_config(), saved)
        self.assertEqual(json.loads(self.config_path.read_text(encoding='utf-8')), saved)

    def test_condition_name_uses_same_safe_editing_path(self):
        self.click_and_type(self.window.table_conds, 0, 2, '无线充电')
        saved = self.window.save_project_config()
        self.assertEqual(saved['conditions'][0]['name'], '无线充电')
        self.assertEqual(saved['conditions'][0]['id'], 'existing')

    def test_component_type_library_keeps_project_and_preset_limit_snapshots(self):
        def edit_library(limit):
            def fill_dialog():
                dialog = self.app.activeModalWidget()
                table = dialog.findChild(gui.QTableWidget)
                table.item(0, 0).setText('外壳')
                table.item(0, 1).setText(limit)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == '保存').click()
            gui.QTimer.singleShot(0, fill_dialog)
            self.window.manage_component_types()

        def choose(row, name):
            combo = self.window.table_channels.cellWidget(row, 3)
            combo.setCurrentIndex(combo.findData(name))
            combo.activated[int].emit(combo.currentIndex())

        edit_library('48')
        for row, name in enumerate(('背壳右边', '背壳中间')):
            self.window.table_channels.item(row, 1).setText(name)
            choose(row, '外壳')
        saved = self.window.save_project_config()['channels']
        self.save_preset()
        self.assertEqual([(ch['component_type'], ch['limit']) for ch in saved], [('外壳', '48')]*2)
        edit_library('52')
        self.window.on_project_changed()
        self.assertEqual(self.window.collect_channel_config(), saved)
        self.assertEqual(self.window.read_channel_presets()[0][1]['channels'], saved)
        choose(0, '外壳')
        self.assertEqual(self.window.table_channels.item(0, 2).text(), '52')
        self.assertEqual(self.window.table_channels.item(1, 2).text(), '48')
        choose(0, '')
        self.assertEqual(self.window.table_channels.item(0, 2).text(), '')
        with patch.object(gui, 'get_base_dir', return_value=self.directory.name):
            reopened = gui.ThermalApp()
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.component_limits, {'外壳': '52'})
        self.assertEqual(reopened.collect_channel_config(), saved)

    def test_peak_choices_follow_library_across_projects_and_restarts(self):
        window = self.window
        path = Path(window.type_library_path)
        path.write_text(json.dumps({'外壳': '48', '电芯': '60'}), encoding='utf-8')

        def edit(parent, toggle, action='保存'):
            observed = []

            def fill_dialog():
                dialog = self.app.activeModalWidget()
                table = dialog.findChild(gui.QTableWidget)
                for row in range(table.rowCount()):
                    box = table.cellWidget(row, 2).findChild(gui.QCheckBox)
                    observed.append(box.isChecked())
                    if row in toggle:
                        QTest.mouseClick(box, Qt.LeftButton)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == action).click()

            gui.QTimer.singleShot(0, fill_dialog)
            parent.manage_component_types()
            return observed

        self.assertEqual(edit(window, [0, 1]), [False, False])
        self.assertEqual(window.peak_types, {'外壳', '电芯'})
        self.assertEqual(edit(window, [0], '取消'), [True, True])
        self.assertEqual(edit(window, [1]), [True, True])
        self.assertEqual(window.peak_types, {'外壳'})
        self.assertNotIn('peak_types', window.save_project_config())
        report = self.config_path.with_suffix('.xlsx')
        report.touch()
        (self.config_path.parent / 'second.json').write_text(json.dumps({
            'project_excel': str(report),
            'channels': [{'hardware_name': '101 (℃)', 'enabled': True, 'custom_name': '灯显',
                          'component_type': '外壳', 'limit': '48'}],
            'conditions': [{'name': '充电', 'id': 'c1', 'enabled': True, 'csv': '测温.csv'}],
        }), encoding='utf-8')
        reopened = gui.ThermalApp(data_dir=self.directory.name)
        self.addCleanup(reopened.close)
        reopened.cbo_projects.setCurrentText('second')
        self.assertEqual(reopened.component_limits, {'外壳': '48', '电芯': '60'})
        self.assertEqual(reopened.peak_types, {'外壳'})
        with patch.object(gui, 'WorkerThread') as worker:
            worker.return_value.isRunning.return_value = False
            reopened.run_generation()
            self.assertEqual(worker.call_args.args[4]['peak_types'], ['外壳'])
        self.assertEqual(edit(window, [0]), [True, False])
        self.assertEqual(window.read_component_library(), ({'外壳': '48', '电芯': '60'}, set()))
        self.assertEqual(reopened.report_peak_types(), [])

    def test_development_db_picker_saves_binding_and_keeps_it_after_bad_input(self):
        root = Path(self.directory.name)
        project = root / 'dev_data' / 'configs' / 'test.json'
        project.parent.mkdir(parents=True)
        project.write_bytes(self.config_path.read_bytes())
        path = root / '曲线.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE table_1(Unix, VBUS, IBUS)')
            db.executemany('INSERT INTO table_1 VALUES (?,?,?)',
                           [(i, 9, 2 if i < 30 else 1) for i in range(60)])
        with patch.object(gui, 'get_base_dir', return_value=str(root)):
            window = gui.ThermalApp(development=True)
        self.addCleanup(window.close)
        table = window.table_conds
        self.assertEqual(table.horizontalHeaderItem(5).text(), 'Power-Z DB')
        self.assertEqual(self.window.table_conds.horizontalHeaderItem(5).text(), 'Power-Z DB')
        picker = table.cellWidget(0, 5)
        choose = picker.findChildren(QPushButton)[0]

        def wait_for_import():
            for _ in range(200):
                QTest.qWait(10)
                if window.centralWidget().isEnabled():
                    return
            self.fail('DB 导入未完成')

        with patch.object(gui.QFileDialog, 'getOpenFileName', return_value=(str(path), '')):
            choose.click()
            wait_for_import()
        saved = json.loads(project.read_text(encoding='utf-8'))
        phases = saved['conditions'][0]['phases']
        self.assertEqual(phases['db_path'], str(path))
        self.assertEqual(phases['events'][0]['seconds'], 30.0)
        self.assertEqual(picker.findChild(QLineEdit).text(), path.name)
        invalid = root / '无效.db'
        invalid.write_bytes(b'invalid')
        with patch.object(gui.QFileDialog, 'getOpenFileName', return_value=(str(invalid), '')), \
                patch.object(gui.QMessageBox, 'warning') as warning:
            choose.click()
            wait_for_import()
            warning.assert_called_once()
        self.assertEqual(json.loads(project.read_text(encoding='utf-8')), saved)
        window.on_project_changed()
        picker = table.cellWidget(0, 5)
        self.assertEqual(picker.findChild(QLineEdit).text(), path.name)
        picker.findChildren(QPushButton)[1].click()
        settings = json.loads(project.read_text(encoding='utf-8'))['conditions'][0]['phases']
        self.assertEqual(settings['source'], 'picture')
        self.assertNotIn('db_path', settings)
        self.assertNotIn('events', settings)

    def click_save(self):
        button = next(b for b in self.window.findChildren(gui.QPushButton)
                      if '保存当前配置' in b.text())
        QTest.mouseClick(button, Qt.LeftButton)

    def test_save_button_recreates_missing_config_folder(self):
        config_dir = self.config_path.parent
        config_dir.rename(config_dir.with_name('moved_configs'))
        self.click_save()
        saved = json.loads(self.config_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['conditions'][0]['id'], 'existing')

    def test_save_failure_preserves_existing_config(self):
        original = self.config_path.read_bytes()
        self.window.table_conds.item(0, 2).setText('新的工况名')
        with patch.object(gui.os, 'replace', side_effect=PermissionError('locked')):
            with patch.object(gui.QMessageBox, 'warning') as warning:
                self.click_save()
        warning.assert_called_once()
        self.assertEqual(self.config_path.read_bytes(), original)
        self.assertEqual(list(self.config_path.parent.iterdir()), [self.config_path])

    def save_preset(self, name='通用布点'):
        with patch.object(gui.QInputDialog, 'getText', return_value=(name, True)):
            self.window.save_channel_preset()

    def test_channel_preset_survives_restart_and_applies_to_new_project(self):
        channels = [
            {'hardware_name': '304 (℃)', 'enabled': True, 'custom_name': '板端NTC', 'limit': '65'},
            {'hardware_name': '320 (℃)', 'enabled': False, 'custom_name': '环境', 'limit': ''},
        ]
        self.window.apply_channel_config(channels)
        self.save_preset('通道/布点方案')
        presets = self.window.read_channel_presets()
        self.assertEqual(len(presets), 1)
        self.assertEqual(presets[0][1]['channels'], channels)
        target = self.config_path.with_name('new.json')
        target.write_text(json.dumps({'project_excel': 'new_report.xlsx', 'conditions': [
            {'id': 'new', 'name': '新工况', 'csv': 'new.csv', 'powerz': 'power.png', 'status': '待生成'}
        ], 'channels': [{'hardware_name': '101 (℃)', 'enabled': True,
                         'custom_name': '旧通道', 'limit': '30'}]}), encoding='utf-8')
        with patch.object(gui, 'get_base_dir', return_value=self.directory.name):
            reopened = gui.ThermalApp()
        try:
            reopened.cbo_projects.setCurrentText('new')
            before = reopened.collect_project_config()
            with patch.object(gui.QInputDialog, 'getItem', return_value=('通道/布点方案', True)):
                with patch.object(gui.QMessageBox, 'question', return_value=gui.QMessageBox.Yes):
                    reopened.apply_channel_preset()
            saved = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(saved['channels'], channels)
            for key in before.keys() - {'channels'}:
                self.assertEqual(saved[key], before[key])
            reopened.on_project_changed()
            self.assertEqual(reopened.collect_channel_config(), channels)
        finally:
            reopened.close()

    def test_preset_overwrite_cancel_and_write_failure_preserve_saved_file(self):
        self.save_preset()
        path = Path(self.window.read_channel_presets()[0][0])
        original = path.read_bytes()
        self.window.table_channels.item(0, 1).setText('更改')
        with patch.object(gui.QMessageBox, 'question', return_value=gui.QMessageBox.No):
            self.save_preset()
        self.assertEqual(path.read_bytes(), original)
        with patch.object(gui.QMessageBox, 'question', return_value=gui.QMessageBox.Yes):
            with patch.object(gui.os, 'replace', side_effect=PermissionError('locked')):
                with patch.object(gui.QMessageBox, 'warning') as warning:
                    self.save_preset()
        warning.assert_called_once()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_invalid_preset_does_not_partially_apply_channels(self):
        self.save_preset()
        path = Path(self.window.read_channel_presets()[0][0])
        value = json.loads(path.read_text(encoding='utf-8'))
        value['channels'] = [{'hardware_name': '999 (℃)', 'enabled': True,
                              'custom_name': '错误', 'limit': ''}]
        path.write_text(json.dumps(value), encoding='utf-8')
        before = self.window.collect_project_config()
        with patch.object(gui.QMessageBox, 'warning') as warning:
            self.window.apply_channel_preset()
        warning.assert_called_once()
        self.assertEqual(self.window.collect_project_config(), before)

    def test_checkbox_still_toggles_without_editing_label(self):
        table = self.window.table_channels
        checkbox = table.cellWidget(0, 0).findChild(gui.QCheckBox)
        QTest.mouseClick(checkbox, Qt.LeftButton)
        self.assertTrue(checkbox.isChecked())
        QTest.mouseClick(checkbox, Qt.LeftButton)
        self.assertFalse(checkbox.isChecked())

    def test_move_condition_keeps_pending_edits_bindings_and_actions(self):
        w = self.window
        table = w.table_conds
        self.assertFalse(w.btn_cond_up.isEnabled())
        self.assertFalse(w.btn_cond_down.isEnabled())
        table.selectRow(0)
        self.assertFalse(w.btn_cond_down.isEnabled())
        w.add_cond_row('原工况', 'test.csv', 'test.png', False, '已插入', 'second',
                       {'db_path': 'test.db', 'events': [{'label': '降档'}]})
        self.assertTrue(w.btn_cond_down.isEnabled())
        table.cellWidget(1, 3).findChild(QLineEdit).setText('new.csv')
        before = w.collect_conditions()
        QTest.mouseClick(w.btn_cond_down, Qt.LeftButton)
        self.assertEqual(w.collect_conditions(), before[::-1])
        self.assertEqual(w.selected_condition_rows(), [1])
        self.assertFalse(w.btn_cond_down.isEnabled())
        self.assertEqual(table.cellWidget(0, 5).findChild(QLineEdit).text(), 'test.db')
        with patch.object(w, 'delete_conditions') as delete:
            table.cellWidget(0, 6).click()
            delete.assert_called_once_with(['second'])
        self.click_and_type(table, 0, 2, '移动后改名')
        before[1]['name'] = '移动后改名'
        w.save_project_config()
        w.on_project_changed()
        self.assertEqual(w.collect_conditions(), before[::-1])
        self.assertFalse(w.btn_cond_up.isEnabled())
        self.assertFalse(w.btn_cond_down.isEnabled())

    def test_move_multiple_condition_groups_repeatedly(self):
        w = self.window
        table = w.table_conds
        for i in range(1, 6):
            w.add_cond_row(str(i))
        for row in (2, 3, 5):
            table.selectionModel().select(table.model().index(row, 1),
                                          QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self.assertFalse(w.btn_cond_down.isEnabled())
        w.btn_cond_up.click()
        w.btn_cond_up.click()
        self.assertEqual(w.selected_condition_rows(), [0, 1, 3])
        self.assertFalse(w.btn_cond_up.isEnabled())
        self.assertEqual([c['name'] for c in w.collect_conditions()],
                         ['2', '3', '原工况', '5', '1', '4'])
        w.btn_cond_down.click()
        self.assertEqual(w.selected_condition_rows(), [1, 2, 4])
        self.assertEqual([c['name'] for c in w.collect_conditions()],
                         ['原工况', '2', '3', '1', '5', '4'])

    def test_multi_selection_confirmation_can_be_cancelled(self):
        self.window.add_cond_row('第二工况')
        self.window.add_cond_row('第三工况')
        table = self.window.table_conds
        selection = table.selectionModel()
        for row in (0, 2):
            selection.select(table.model().index(row, 2),
                             QItemSelectionModel.Select | QItemSelectionModel.Rows)
        with patch.object(gui.QMessageBox, 'question', return_value=gui.QMessageBox.No) as ask:
            self.window.delete_selected_conditions()
        self.assertEqual(table.rowCount(), 3)
        message = ask.call_args.args[2]
        self.assertIn('原工况', message)
        self.assertIn('第三工况', message)
        self.assertNotIn('第二工况', message)


if __name__ == '__main__':
    unittest.main()
