"""The server sees a 404, only the mini parses files, and the reviewer sees bounded prose."""
import shutil
import unittest
from unittest.mock import Mock, patch

from bounty import daily, daily_review, daily_sources, daily_work
from bounty.daily_text import pdf_prose
from bounty.db import connect
from tests.test_daily import Fixture, DAY, paper, send
from tests.test_daily_review import compare
from tests.test_daily_reading import QUOTE
from daily_writer import pdf as pdf


def sample():
    stream = 'BT /F1 11 Tf 35 760 Td 12 TL\n'+('('+QUOTE+') Tj T*\n')*45+'ET'
    objects = ['<< /Type /Catalog /Pages 2 0 R >>','<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
               '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
               '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream']
    body = '%PDF-1.4\n'
    entries = '0000000000 65535 f \n'
    for i,text in enumerate(objects,1):
        entries += f'{len(body):010} 00000 n \n'
        body += f'{i} 0 obj\n{text}\nendobj\n'
    return (body+f'xref\n0 6\n{entries}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF\n').encode()


class Pdf(Fixture):
    def job(self):
        daily.ingest(self.path,DAY,[paper(1)])
        for _ in range(2):
            job = daily_work.next_one(self.path)
            send(self.path,job,compare(job))
        fake = Mock()
        fake.evidence.side_effect = daily_sources.MissingHTML()
        self.assertTrue(daily_review.prepare(self.path,fake))
        job = daily_work.next_one(self.path)
        self.assertEqual(job['phase'],'pdf')
        self.assertEqual(set(job['items'][0]),{'id','url','kind'})
        return job

    def test_404_only_and_prose_never_includes_misaligned_table_data(self):
        with patch('bounty.daily_sources.http.client.HTTPSConnection') as connection:
            reply = connection.return_value.getresponse.return_value
            reply.status = 404
            with self.assertRaises(daily_sources.MissingHTML):
                daily_sources._get('arxiv.org','/html/0000.00001v1',1024)
            reply.status = 500
            with self.assertRaises(OSError) as exc:
                daily_sources._get('arxiv.org','/html/0000.00001v1',1024)
            self.assertNotIsInstance(exc.exception,daily_sources.MissingHTML)
        job = self.job()
        data = (QUOTE+'\n')*40+'Table 3. Comparison 96.3\nOurs    97.8   42.5\n'
        get = Mock(return_value=b'%PDF-')
        with patch.object(pdf,'next_read',0.0):
            result = pdf.read(job['items'][0],get,lambda raw:pdf_prose(data))
        self.assertEqual(get.call_args.args,('arxiv.org','/pdf/2612.00001v1',pdf.MAX_FILE))
        send(self.path,job,[result])
        check = daily_work.next_one(self.path)
        self.assertEqual(check['phase'],'review')
        item = check['items'][0]
        self.assertIn('PDF',item['coverage'])
        self.assertIn(QUOTE,item['text'])
        self.assertNotIn('97.8',item['text'])
        self.assertNotIn('96.3',item['text'])

    def test_no_text_is_not_a_negative_review(self):
        job = self.job()
        for broken in ('short','\ufffd'*2000,'=^~ '*1000,'123456 abcdef '*300):
            self.assertFalse(pdf_prose(broken))
        send(self.path,job,[dict(id=1,text='Too short')])
        self.assertIsNone(daily_work.next_one(self.path))
        with connect(self.path) as db:
            row = db.execute('SELECT stage,assessment FROM daily_items').fetchone()
            self.assertEqual(row['stage'],'failed')
            self.assertIn('没拿到全文',row['assessment'])
            self.assertNotIn('一般',row['assessment'])

    def test_private_endpoints_unknown_urls_large_and_slow_output(self):
        fake = Mock()
        with self.assertRaises(ValueError):
            pdf.read(dict(url='https://example.org/abs/0000.00001',kind='paper'),fake)
        fake.assert_not_called()
        with patch.object(pdf.shutil,'which',return_value='pdftotext'),patch.object(pdf.subprocess,'Popen') as start:
            self.assertEqual(pdf.parse(b'html'),'')
            start.assert_not_called()
            sub = start.return_value.__enter__.return_value
            sub.stdout.read.return_value = b'%PDF-'+b'a'*pdf.MAX_OUTPUT
            self.assertEqual(pdf.parse(b'%PDF-'),'')
            sub.kill.assert_called_once()
            sub.stdout.read.return_value = (QUOTE*50).encode()
            sub.wait.return_value = -9
            self.assertEqual(pdf.parse(b'%PDF-'),'')
            self.assertEqual(sub.stdout.read.call_args.args[0],pdf.MAX_OUTPUT+1)

    @unittest.skipUnless(shutil.which('pdftotext'),'mini-only public PDF parser is optional')
    def test_local_poppler_with_generated_pdf(self):
        self.assertIn(QUOTE,pdf.parse(sample()))
