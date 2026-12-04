"""Read-only Python identity metadata and insertion plans for a protected Host writer.

No function writes a file or permits storage. A generated plan is not a durable
identity; the existing verified-object TxF writer and readback must confirm it.
"""
import ast
import hashlib
import io
import re
import tokenize

from utils.script_identity import canonical_script_id

MAX_SOURCE_BYTES = 8 * 1024 * 1024


def inspect_python_identity(source):
    if not isinstance(source, bytes) or len(source) > MAX_SOURCE_BYTES:
        raise ValueError('A bounded original source byte snapshot is required')
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    try:
        tokens = list(tokenize.tokenize(io.BytesIO(source).readline))
    except tokenize.TokenError as error:
        raise ValueError('The Python source is lexically ambiguous') from error
    # Parse without importing or evaluating source, including its declared encoding.
    ast.parse(source)
    identities, encodings = [], []
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        match = re.fullmatch(r'#\s*@(id|idEncoding)\b(.*)', token.string)
        if match:
            (identities if match.group(1) == 'id' else encodings).append(match.group(2).strip())
    if len(identities) > 1 or len(encodings) > 1:
        raise ValueError('Ambiguous Python identity metadata')
    if encodings and encodings[0] != 'base62':
        raise ValueError('Unsupported Python identity encoding')
    source_id = identities[0] if identities else None
    script_id = canonical_script_id(source_id) if source_id is not None else None
    if source_id is not None and script_id is None:
        raise ValueError('Invalid Python persistent script ID')
    if encodings and source_id is not None and len(source_id) != 22:
        raise ValueError('Base62 encoding requires a fixed-width Base62 source ID')
    return {'scriptId': script_id, 'sourceId': source_id, 'encoding': encoding,
            'sourceSha256': hashlib.sha256(source).hexdigest(), 'tokens': tokens}


def plan_missing_python_identity(source, new_source_id):
    """Return an insertion-only byte edit, preserving header and all original bytes."""
    if not isinstance(new_source_id, str) or not re.fullmatch(r'[0-9A-Za-z]{22}', new_source_id):
        raise ValueError('The protected assignment requires a Base62 short ID')
    canonical = canonical_script_id(new_source_id)
    if canonical is None:
        raise ValueError('Invalid Base62 short ID')
    observed = inspect_python_identity(source)
    if observed['sourceId'] is not None:
        raise ValueError('An existing identity must never be replaced')
    # Insert before the first executable line. This keeps shebang and eligible
    # first/second-line encoding cookies in their original positions, and keeps
    # the complete leading command-comment header as the scanner's first item.
    ignored = {tokenize.ENCODING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
               tokenize.ENDMARKER, tokenize.DEDENT}
    first = next((token for token in observed['tokens'] if token.type not in ignored), None)
    lines = source.splitlines(keepends=True)
    offset = sum(len(line) for line in lines[:first.start[0] - 1]) if first else len(source)
    if offset == 0 and source.startswith(b'\xef\xbb\xbf'):
        offset = 3
    newline = re.search(br'\r\n|\n|\r', source)
    eol = newline.group() if newline else b'\n'
    prefix = source[:offset]
    separator = b'' if not prefix or prefix == b'\xef\xbb\xbf' or prefix.endswith((b'\r', b'\n')) else eol
    inserted = separator + b'# @id ' + new_source_id.encode('ascii') + eol
    replacement = source[:offset] + inserted + source[offset:]
    checked = inspect_python_identity(replacement)
    if checked['scriptId'] != canonical or checked['sourceId'] != new_source_id or checked['encoding'] != observed['encoding']:
        raise ValueError('The insertion cannot preserve the Python source identity and encoding')
    return {'offset': offset, 'text': inserted.decode('ascii'), 'bytes': inserted,
            'newId': canonical, 'newToken': new_source_id, 'encoding': observed['encoding'],
            'sourceSha256': observed['sourceSha256'],
            'resultSha256': checked['sourceSha256']}
