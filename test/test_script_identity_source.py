import unittest

from utils.script_identity import base62_script_id
from utils.script_identity_source import inspect_python_identity, plan_missing_python_identity


ID = base62_script_id('11111111-1111-4111-8111-111111111111')


class PythonIdentitySourceTests(unittest.TestCase):
    def verify(self, source):
        plan = plan_missing_python_identity(source, ID)
        result = source[:plan['offset']] + plan['bytes'] + source[plan['offset']:]
        self.assertEqual(result[:plan['offset']] + result[plan['offset'] + len(plan['bytes']):], source)
        self.assertEqual(inspect_python_identity(result)['scriptId'], plan['newId'])
        return plan, result

    def test_shebang_encoding_and_leading_command_header_stay_in_place(self):
        source = b'#!/usr/bin/env python\r\n# -*- coding: utf-8 -*-\r\n# >> title\r\n\r\nx = 1\r\n'
        _, result = self.verify(source)
        self.assertTrue(result.startswith(source[:source.index(b'x =')]))
        self.assertNotIn(b'\n', result.replace(b'\r\n', b''))

    def test_encoding_cookie_on_first_and_second_lines_and_non_utf8_bytes(self):
        for source in [b'# coding: latin-1\nx = "\xe9"\n', b'# header\n# coding: cp1252\nx = "\xe9"\n']:
            _, result = self.verify(source)
            self.assertEqual(result.splitlines()[:2], source.splitlines()[:2] if source.startswith(b'# header') else [source.splitlines()[0], b'# @id ' + ID.encode()])
            self.assertIn(b'\xe9', result)

    def test_utf8_bom_remains_only_at_beginning(self):
        for source in [b'\xef\xbb\xbfx = 1\n', b'\xef\xbb\xbf# header\r\nx = 1\r\n', b'\xef\xbb\xbf']:
            _, result = self.verify(source)
            self.assertTrue(result.startswith(b'\xef\xbb\xbf'))
            self.assertEqual(result.count(b'\xef\xbb\xbf'), 1)

    def test_empty_header_only_and_no_final_newline_are_insertion_only(self):
        for source in [b'', b'# header', b'#!/bin/python', b'# coding: utf-8', b'x = 1']:
            self.verify(source)

    def test_strings_do_not_declare_ids_and_existing_ids_are_never_rewritten(self):
        self.verify(b'x = "# @id bad"\n')
        for token in [ID, '11111111-1111-4111-8111-111111111111', '11111111111141118111111111111111']:
            source = ('# @id ' + token + '\nx = 1\n').encode()
            self.assertEqual(inspect_python_identity(source)['scriptId'], '11111111-1111-4111-8111-111111111111')
            with self.assertRaises(ValueError):
                plan_missing_python_identity(source, ID)

    def test_duplicate_invalid_and_unsupported_metadata_reject(self):
        for source in [b'# @id bad\nx = 1\n', ('# @id ' + ID + '\n# @id ' + ID + '\nx = 1\n').encode(), b'# @idEncoding base64url\nx = 1\n']:
            with self.assertRaises(ValueError):
                self.verify(source)
        for token in ['0' * 22, 'z' * 22, 'not-an-id', '11111111-1111-4111-8111-111111111111']:
            with self.assertRaises(ValueError):
                plan_missing_python_identity(b'x = 1\n', token)

    def test_invalid_python_or_encoding_fail_without_file_effects(self):
        for source in [b'x = (', b'# coding: does-not-exist\nx = 1\n', b'x = "\xff"\n']:
            with self.assertRaises((ValueError, SyntaxError, LookupError)):
                self.verify(source)


if __name__ == '__main__':
    unittest.main()
