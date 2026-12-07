# daily-lab

One small, **working, tested** piece of engineering every day.

No empty commits. No "chore: update". No streak farming. If a day shows up on my
contribution graph, there is a file in here that runs and a test that passes.

---

## Why this exists

I learn by building the thing, not by reading about it. This repo is 60 days of
that: rate limiters, ledgers, migrations, race conditions I reproduced on purpose
and then fixed.

The point is not the streak. The point is that after 60 days I own 60 small
things I can explain line by line — and a stranger can open any folder and check
my work in 30 seconds.

## Layout

```
day-001/          one folder per day, numbered, never reused
  README.md       what it is, why, how to run it, what broke
  *.py            the code
  test_*.py       the tests
CURRICULUM.md     the 60 tasks, in order
LOG.md            day -> task -> status -> link
```

## Rules I hold myself to

1. **It must run.** `python -m pytest day-NNN` passes before the commit lands.
2. **The README must explain the tradeoff.** Not what the code does — what I chose
   and what I gave up.
3. **No copy-paste.** I can read a reference, but the code is typed by me and I
   can defend every branch.
4. **A day can be skipped, never faked.** If I miss a day, the log says so.

## Run everything

```bash
pip install pytest
python -m pytest -q
```

---

<sub>Curriculum: [CURRICULUM.md](CURRICULUM.md) · Progress: [LOG.md](LOG.md)</sub>
