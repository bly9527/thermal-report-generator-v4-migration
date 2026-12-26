import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import openpyxl
import thermal_processor as processor


class MeasurementImportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.channels = [{'hardware_name': '101 (℃)'}]
        self.header = ['扫描时间', '编号', '101 (℃)']
        self.stamp = datetime(2026, 12, 23, 17, 26, 31, 68000)

    def prepare(self, path):
        return processor._prepare_condition({'name': '放电', 'csv': str(path)}, self.channels)

    def test_first_matching_sheet_matches_legacy_csv(self):
        csv = self.root / '旧.csv'
        csv.write_text(','.join(self.header) + f'\n{self.stamp},1,0\n', encoding='gb18030')
        path = self.root / '多表.XLSX'
        book = openpyxl.Workbook()
        book.active.append(['说明'])
        for title, value in [('测温', 0), ('其他', 100)]:
            sheet = book.create_sheet(title)
            sheet.append(['设备'])
            sheet.append(self.header)
            sheet.append([self.stamp, 1, value])
        book.save(path)
        before = path.read_bytes()
        self.assertEqual(processor.parse_csv_channels(path), ['101 (℃)'])
        result = self.prepare(path)
        self.assertEqual(result['source_sheet'], '测温')
        self.assertEqual(result['header_row'], 2)
        self.assertEqual(result['data'], self.prepare(csv)['data'])
        self.assertEqual(result['maxima'], [0])
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_sources_identify_file(self):
        path = self.root / '异常.xlsx'
        path.write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, '异常.xlsx'):
            self.prepare(path)
        book = openpyxl.Workbook()
        book.save(path)
        with self.assertRaisesRegex(ValueError, '异常.xlsx.*表头'):
            self.prepare(path)
        book.active.append(['扫描时间', '编号', '103 (℃)'])
        book.save(path)
        with self.assertRaisesRegex(ValueError, '异常.xlsx.*缺少通道.*101'):
            self.prepare(path)
        path = self.root / '异常.xls'
        path.touch()
        with patch.object(processor, '_create_spreadsheet_application',
                          side_effect=RuntimeError('无法启动 Excel 或 WPS')):
            with self.assertRaisesRegex(ValueError, '异常.xls.*无法启动'):
                self.prepare(path)

    @unittest.skipUnless(os.environ.get('THERMAL_EXCEL_TEST') == '1', 'requires Excel or WPS')
    def test_native_xls_offset_and_time(self):
        path = self.root / '原始.xls'
        app = processor._create_spreadsheet_application(lambda _: None)
        self.addCleanup(app.Quit)
        app.DisplayAlerts = False
        book = app.Workbooks.Add()
        try:
            sheet = book.Worksheets(1)
            sheet.Range('B3:D4').Value2 = (tuple(self.header),
                                            (processor.to_excel(self.stamp), 1, 23.5))
            book.SaveAs(str(path), 56)
        finally:
            book.Close(False)
        result = self.prepare(path)
        self.assertEqual(result['header_row'], 3)
        self.assertEqual(result['data'], [(processor.to_excel(self.stamp), 1, 23.5)])
