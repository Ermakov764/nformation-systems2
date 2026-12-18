#!/usr/bin/env python3
"""Воспроизводимая проверка некорректных токенов; без сети и без БД."""
import os
import random
import string
import time
from unittest.mock import patch
from service_b_business.app.auth import create_session, read_session

SEED = 569392024
CASES = 10000
randomizer = random.Random(SEED)
alphabet = string.ascii_letters + string.digits + '-_=.$!%/ \n' + 'я界'
start = time.monotonic()
with patch.dict(os.environ, {'SESSION_SECRET': 'test-only-secret-' * 4}):
    good = create_session('fuzz-user', 'duty', 1)
    assert read_session(good)['username'] == 'fuzz-user'
    for i in range(CASES):
        if i % 2:
            value = ''.join(randomizer.choices(alphabet, k=randomizer.randrange(0, 257)))
        else:
            pos = randomizer.randrange(len(good))
            value = good[:pos] + ('X' if good[pos] != 'X' else 'Y') + good[pos + 1:]
        if read_session(value) is not None:
            raise AssertionError(f'Некорректный токен принят: случай {i}')
print(f'Случаев: {CASES}; seed: {SEED}; ошибки: 0; время: {time.monotonic()-start:.3f} с')
