# moodle-cloud-monitor

Watches the Cihan University e-learning system for course-file, deadline and
timetable changes — plus private grade alerts for the admin — and reports to
Telegram through a Cloudflare Worker relay.

Each time the external scheduler triggers GitHub Actions, `goldilocks.py` compares the
current courses with one Supabase row. The v2.6.2 release adds lecturer labels,
assignment and quiz details, timetable swaps, individual folder changes and
best-effort PDF comparisons. Shared downloads may prompt for a Moodle login.

- **Operations, restarts, semester flips:** [RUNBOOK.md](RUNBOOK.md)
- **Release notes:** [CHANGES.md](CHANGES.md)

Offline regression tests (Python 3.12, Linux):

```sh
python -m pip install aiohttp==3.14.3 beautifulsoup4==4.15.0 pypdf==7.4.0
python -m unittest discover -s tests
```
