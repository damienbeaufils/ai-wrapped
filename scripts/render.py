#!/usr/bin/env python3
"""Merge stats.json and copy.json into one self-contained wrapped.html, then print the TL;DR.

    python3 render.py [--dir ~/ai-wrapped-2026] [--no-open]

Refuses copy with unknown keys, text too long for its card, or 7+ words in a row from a prompt.
"""
import argparse
import datetime as dt
import json
import re
import sys
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import extract  # noqa: E402

CARDS = ('intro empty hours prompts models projects languages tools clock days sessions words lineup tokens '
         'personality summary notes').split()
CAPS = {'title': 48, 'line': 140, 'why': 220, 'tldr': 140}
SHINGLE = 7  # words in a row shared with a prompt: long enough to be a quote, not a common phrase


def shingles(text):
    w = re.findall(r'\w+', text.lower())
    return {' '.join(w[i:i + SHINGLE]) for i in range(len(w) - SHINGLE + 1)}


def check(copy, year):
    # Every key is checked: wrapped.html embeds copy.json whole, and it is the file people share.
    if not isinstance(copy, dict):
        return ['copy.json: must be an object with lang, cards, personality and tldr']
    errors, texts = [f'{k}: unknown key, use lang, cards, personality or tldr' for k in copy
                     if k not in ('lang', 'cards', 'personality', 'tldr')], []
    lang = copy.get('lang', 'en')
    if not (isinstance(lang, str) and re.fullmatch(r'[a-z]{2,3}(-[A-Za-z0-9]{2,8})*', lang)):
        errors.append(f'lang: {lang!r} is not a language tag, write one like en, fr or pt-BR')
    cards = copy.get('cards') or {}
    for card, fields in (cards.items() if isinstance(cards, dict) else []):
        if card not in CARDS:
            errors.append(f'cards.{card}: unknown card, use one of {", ".join(CARDS)}')
        if not isinstance(fields, dict):
            errors.append(f'cards.{card}: must be an object with title and/or line')
            continue
        for k, v in fields.items():
            if k in ('title', 'line'):
                texts.append((f'cards.{card}.{k}', k, v))
            else:
                errors.append(f'cards.{card}.{k}: only title and line are allowed')
    if not isinstance(cards, dict):
        errors.append('cards: must be an object keyed by card id')
    pers = copy.get('personality') or {}
    if not isinstance(pers, dict) or set(pers) - {'why'}:
        errors.append('personality: only {"why": "..."} is allowed, the code and name are fixed')
    elif 'why' in pers:
        texts.append(('personality.why', 'why', pers['why']))
    tldr = copy.get('tldr')
    if not (isinstance(tldr, list) and 3 <= len(tldr) <= 5):
        errors.append('tldr: must be a list of 3 to 5 bullets')
    else:
        texts += [(f'tldr[{i}]', 'tldr', t) for i, t in enumerate(tldr)]
    for where, kind, text in texts:
        if not isinstance(text, str):
            errors.append(f'{where}: must be a string')
        elif len(text) > CAPS[kind]:
            errors.append(f'{where}: {len(text)} chars, max {CAPS[kind]}')
    extract.set_year(year)
    field_of = {s: where for where, _, t in texts if isinstance(t, str) for s in shingles(t)}
    if field_of:
        hits = set().union(*(field_of.keys() & shingles(p) for p in extract.prompt_texts()))
        # Name the field only: echoing the matched words would leak prompt text into the terminal.
        errors += [f'{w}: quotes one of your prompts, rewrite it from stats.json numbers only'
                   for w in sorted({field_of[s] for s in hits})]
    return errors


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--dir', help='folder holding stats.json and copy.json (default ~/ai-wrapped-YEAR)')
    ap.add_argument('--no-open', action='store_true')
    a = ap.parse_args()
    out = Path(a.dir or Path.home() / f'ai-wrapped-{dt.date.today().year}').expanduser()
    stats = json.loads((out / 'stats.json').read_text(encoding='utf-8'))
    try:
        copy = json.loads((out / 'copy.json').read_text(encoding='utf-8'))
    except ValueError as e:
        sys.exit(f'copy.json rejected:\n- not valid JSON: {e}')
    errors = check(copy, stats['year'])
    if errors:
        sys.exit('copy.json rejected:\n- ' + '\n- '.join(errors))
    data = json.dumps(dict(stats=stats, copy=copy), ensure_ascii=False).replace('</', '<\\/')
    html = (HERE.parent / 'assets/template.html').read_text(encoding='utf-8').replace('/*__DATA__*/null', data, 1)
    (out / 'wrapped.html').write_text(html, encoding='utf-8')
    print('TL;DR')
    for t in copy['tldr']:
        print(f'- {t}')
    print(out / 'wrapped.html')
    if not a.no_open:
        webbrowser.open((out / 'wrapped.html').as_uri())


if __name__ == '__main__':
    main()
