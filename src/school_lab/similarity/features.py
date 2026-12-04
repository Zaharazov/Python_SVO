import ast
import io
import tokenize
from dataclasses import dataclass

TokenValue = tuple[str, str]
Feature = tuple[TokenValue, ...]

SKIP = {
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
    tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.ENCODING,
}

class InvalidSource(ValueError):
    pass

@dataclass(frozen=True, slots=True)
class LocatedToken:
    value: TokenValue
    start_line: int
    end_line: int

@dataclass(frozen=True, slots=True)
class Occurrence:
    feature: Feature
    start_line: int
    end_line: int

def source_tokens(source: str) -> list[LocatedToken]:
    try:
        ast.parse(source)
        result = []
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type in SKIP:
                continue
            if token.type == tokenize.ERRORTOKEN:
                raise InvalidSource("Недопустимый токен")
            result.append(LocatedToken(
                (tokenize.tok_name[token.type], token.string),
                token.start[0], token.end[0],
            ))
        return result
    except (SyntaxError, tokenize.TokenError) as exc:
        raise InvalidSource(f"Некорректный Python: {exc}") from exc

def ngram_occurrences(tokens: list[LocatedToken], n: int = 3) -> list[Occurrence]:
    if n < 1:
        raise ValueError("n должен быть положительным")
    return [
        Occurrence(tuple(t.value for t in tokens[i:i+n]),
                   tokens[i].start_line, tokens[i+n-1].end_line)
        for i in range(max(0, len(tokens) - n + 1))
    ]

def template_lines(source: str, template: str) -> frozenset[int]:
    lines = source.splitlines()
    pattern = template.splitlines()
    if not pattern:
        return frozenset()
    return frozenset(
        line_no
        for start in range(len(lines) - len(pattern) + 1)
        if lines[start:start + len(pattern)] == pattern
        for line_no in range(start + 1, start + len(pattern) + 1)
    )

def overlaps(start: int, end: int, excluded: frozenset[int]) -> bool:
    return any(line in excluded for line in range(start, end + 1))

def occurrences(
    source: str, template: str = "", n: int = 3, exclude_template: bool = True,
) -> list[Occurrence]:
    excluded = template_lines(source, template) if exclude_template else frozenset()
    return [
        occurrence for occurrence in ngram_occurrences(source_tokens(source), n)
        if not overlaps(occurrence.start_line, occurrence.end_line, excluded)
    ]

def features(
    source: str, template: str = "", n: int = 3, exclude_template: bool = True,
) -> frozenset[Feature]:
    return frozenset(
        occurrence.feature
        for occurrence in occurrences(source, template, n, exclude_template)
    )