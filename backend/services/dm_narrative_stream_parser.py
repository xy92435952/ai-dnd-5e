"""Incrementally read only the top-level JSON narrative string."""

from codecs import getincrementaldecoder
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class NarrativeBeat:
    beat_index: int
    delta_text: str
    narrative_so_far: str


_FENCES = ('```json', '```')
_QUOTE_PAIRS = {'“': '”', '「': '」', '『': '』', '‘': '’'}


class NarrativeStreamParser:
    def __init__(self):
        self._utf8 = getincrementaldecoder('utf-8')()
        self._state = 'root'
        self._fence = ''
        self._key = ''
        self._raw = ''
        self._quoted = False
        self._escape = ''
        self._closers = []
        self._surrogate = ''
        self._text = ''
        self._pending = ''
        self._quote_ends = []
        self._sentence_end = False
        self._period = False
        self._index = 0

    def feed(self, chunk: str | bytes) -> list[NarrativeBeat]:
        beats: list[NarrativeBeat] = []
        try:
            text = self._utf8.decode(chunk) if isinstance(chunk, bytes) else chunk
            for char in text:
                if self._state == 'done':
                    break
                if self._state == 'narrative':
                    self._read_narrative(char, beats)
                else:
                    self._seek(char)
        except (UnicodeError, ValueError, RecursionError):
            self._state = 'done'
        return beats

    def _seek(self, char):
        if self._state == 'root':
            if char.isspace():
                if self._fence and self._fence.lower() not in _FENCES:
                    raise ValueError('Incomplete JSON fence')
            elif char == '{' and (not self._fence or self._fence.lower() in _FENCES):
                self._state = 'key'
            else:
                self._fence += char
                if not any(fence.startswith(self._fence.lower()) for fence in _FENCES):
                    raise ValueError('Expected a JSON object')
        elif self._state == 'key_string':
            self._raw += char
            if self._escape:
                self._escape = ''
            elif char == '\\':
                self._escape = char
            elif char == '"':
                self._key = json.loads(self._raw)
                self._state = 'colon'
        elif self._state == 'skip':
            self._skip_value(char)
        elif not char.isspace():
            if self._state == 'key' and char == '"':
                self._raw, self._state = '"', 'key_string'
            elif self._state == 'key' and char == '}':
                self._state = 'done'
            elif self._state == 'colon' and char == ':':
                self._state = 'value'
            elif self._state == 'value':
                if self._key == 'narrative':
                    self._state = 'narrative' if char == '"' else 'done'
                else:
                    self._raw, self._state = '', 'skip'
                    self._skip_value(char)
            else:
                raise ValueError('Invalid JSON prefix')

    def _skip_value(self, char):
        if self._quoted:
            if self._escape:
                self._escape = ''
            elif char == '\\':
                self._escape = char
            elif char == '"':
                self._quoted = False
        elif char == '"':
            self._quoted = True
        elif char in '{[':
            self._closers.append('}' if char == '{' else ']')
        elif not self._closers and char in ',}':
            json.loads(self._raw)
            self._state = 'key' if char == ',' else 'done'
            return
        elif char in '}]':
            if not self._closers or self._closers.pop() != char:
                raise ValueError('Mismatched JSON delimiter')
        self._raw += char

    def _read_narrative(self, char, beats):
        if self._escape:
            self._escape += char
            if self._escape.startswith('\\u') and len(self._escape) < 6:
                return
            value = json.loads(f'"{self._escape}"')
            self._escape = ''
            if self._surrogate:
                value = (self._surrogate + value).encode('utf-16-le', 'surrogatepass').decode('utf-16-le')
                self._surrogate = ''
            elif 0xD800 <= ord(value) <= 0xDBFF:
                self._surrogate = value
                return
        elif char == '\\':
            self._escape = char
            return
        elif self._surrogate or ord(char) < 0x20:
            raise ValueError('Invalid JSON narrative')
        elif char == '"':
            self._emit(beats)
            self._state = 'done'
            return
        else:
            value = char
        if 0xD800 <= ord(value) <= 0xDFFF:
            raise ValueError('Invalid surrogate')
        self._append(value, beats)

    def _append(self, char, beats):
        closes_quote = bool(self._quote_ends and char == self._quote_ends[-1])
        if self._period:
            if char.isspace() and not self._quote_ends:
                self._emit(beats)
            elif closes_quote:
                self._sentence_end = True
        self._period = char == '.'
        if self._sentence_end and not closes_quote and not char.isspace():
            self._emit(beats)
        self._pending += char
        if char in _QUOTE_PAIRS:
            self._quote_ends.append(_QUOTE_PAIRS[char])
        elif closes_quote:
            self._quote_ends.pop()
        sentence_end = char in '。！？!?' or self._pending.endswith('……')
        if sentence_end and self._quote_ends:
            self._sentence_end = True
        elif sentence_end or (self._sentence_end and closes_quote and not self._quote_ends) or char == '\n':
            self._emit(beats)
        elif len(self._pending) >= 56 and (char in '，；,;' or self._pending.endswith('——')):
            self._emit(beats)

    def _emit(self, beats):
        if not self._pending.strip():
            return
        self._text += self._pending
        beats.append(NarrativeBeat(self._index, self._pending, self._text))
        self._index += 1
        self._pending = ''
        self._sentence_end = False
