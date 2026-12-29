"""Gregory command line (run as the service user).

  python3 -m gregory serve                  run the MCP endpoint (gregory.service)
  python3 -m gregory ask [--skill S] [--file F ...] [--as CLIENT]
                                            answer the prompt on standard input, as a client would get it
  python3 -m gregory check [--corpus FILE] [--as CLIENT]
                                            check the text on standard input (ok or suspicious), or a file of
                                            labelled texts, with the model of [check]
  python3 -m gregory sync-skills            fetch, check and publish the skills (run by a timer)
  python3 -m gregory update [--check] [--yes] [--to vX.Y.Z] [--force]
                                            install the newest release published by you on GitHub
  python3 -m gregory access                 print the access report: which client may use which tool
  python3 -m gregory config-check [--strict]  can this code read the installed config? (--strict: is all set up?)
  python3 -m gregory version
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading

from . import access, backends, config, skills, updater
from .version import __version__


def _asker(paths: config.Paths, log=print):
    from .ask import Asker, Usage

    cfg = config.load_ask(paths.config)
    return Asker(cfg, backends.load(config.load_backend_tables(paths.config), paths.conf),
                 Usage(paths.state / "usage.json", cfg.daily_limit), paths.state / "work",
                 skills=config.load_skills(paths.config), handoff=config.load_handoff(paths.config), log=log)


def _checker(paths: config.Paths, loaded: dict | None = None):
    """The check of private text, or None without a [check] section. Its backend must be marked private."""
    from .ask import Usage
    from .check import Checker

    cfg = config.load_check(paths.config)
    if cfg is None:
        return None
    if loaded is None:
        loaded = backends.load(config.load_backend_tables(paths.config), paths.conf)
    backend = loaded.get(cfg.backend)
    if backend is None:
        raise config.ConfigError(f"[check] backend = {cfg.backend} is not a table under [backends]")
    if not getattr(backend, "private", False):
        raise config.ConfigError(f"[check] backend = {cfg.backend} must be an openai-chat backend with private = true")
    return Checker(cfg, backend, Usage(paths.state / "usage-check.json", cfg.daily_limit))


def _report(paths: config.Paths, bridge) -> dict:
    import datetime as dt

    asker = bridge.asker
    return access.report("gregory", __version__, bridge, paths.token_files(),
                         access.credentials(paths, asker.backends if asker else (), skills=bridge.skills is not None),
                         dt.datetime.now(dt.timezone.utc), extra=access.client_extra(asker) if asker else None)


def _publish_access(paths: config.Paths, bridge) -> None:
    """Write the access report when [access] asks for it. A failure is said, it never stops the service."""
    try:
        cfg = config.load_access(paths.config)
        if cfg is not None:
            access.write(_report(paths, bridge), cfg.dir, cfg.name)
    except Exception as e:  # only the kind of error is said: its text could hold a path
        print(f"access report not written: {type(e).__name__}", file=sys.stderr)


def cmd_access(_: argparse.Namespace) -> int:
    import json

    from .bridge import Bridge

    paths = config.Paths.default()
    bridge = Bridge(_asker(paths, log=lambda *_: None), log=lambda *_: None, skills=config.load_skills(paths.config))
    print(json.dumps(_report(paths, bridge), ensure_ascii=False, indent=1, sort_keys=True))
    return 0


def cmd_serve(_: argparse.Namespace) -> int:
    from .bridge import Bridge, serve

    paths = config.Paths.default()
    tokens = paths.tokens()
    port = config.load_port(paths.config)
    skills_cfg = config.load_skills(paths.config)
    bridge = Bridge(_asker(paths), update=config.load_update(paths.config), checker=_checker(paths),
                    last_result=lambda: updater.last_result(paths.state),
                    skills=skills_cfg,
                    sync_skills=(lambda: skills.sync(skills_cfg, paths.skills_key, paths.state)) if skills_cfg else None,
                    skills_status=lambda: skills.status(paths.state))
    server = serve(bridge, tokens, port)
    updater.mark_running(paths.state)
    _publish_access(paths, bridge)
    print(f"gregory {__version__} on 127.0.0.1:{port} for {', '.join(sorted(tokens))}")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    server.shutdown()
    return 0


def cmd_config_check(a: argparse.Namespace) -> int:
    paths = config.Paths.default()
    tokens = paths.tokens()
    config.load_port(paths.config)
    update = config.load_update(paths.config)
    ask = config.load_ask(paths.config)
    loaded = backends.load(config.load_backend_tables(paths.config), paths.conf)
    if ask.backend and ask.backend not in loaded:
        raise config.ConfigError(f"[ask] backend = {ask.backend} is not a table under [backends]")
    skills_cfg, handoff = config.load_skills(paths.config), config.load_handoff(paths.config)
    access_cfg = config.load_access(paths.config)
    checker = _checker(paths, loaded)
    if a.strict:
        if not ask.backend:
            raise config.ConfigError("[ask] backend is not set")
        for backend in loaded.values():
            backend.check()
        if skills_cfg and not paths.skills_key.is_file():
            raise config.ConfigError("the key for the skills repository is missing (setup/new-skills-key.sh)")
    print(f"config ok (clients: {', '.join(sorted(tokens))}; updates {'on' if update else 'off'}; "
          f"backends: {', '.join(sorted(loaded)) or 'none'}; skills {'on' if skills_cfg else 'off'}; "
          f"handoff {'on' if handoff else 'off'}; check {'on' if checker else 'off'}; "
          f"access report {'on' if access_cfg else 'off'})")
    return 0


def cmd_ask(a: argparse.Namespace) -> int:
    from .ask import Refused

    paths = config.Paths.default()
    try:
        print(_asker(paths, log=lambda line: print(line, file=sys.stderr)).ask(a.client, sys.stdin.read(), a.skill, a.file))
    except Refused as e:
        print(f"rejected: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    """Check the text on standard input, or every line of a corpus file ({"label": "ok"|"suspicious", "text": ...})."""
    import json

    from .ask import Refused
    from .backends import BackendError

    checker = _checker(config.Paths.default())
    if checker is None:
        print("the check is off: add a [check] section to config.toml", file=sys.stderr)
        return 2
    try:
        if not a.corpus:
            print(checker.check(a.client, sys.stdin.read()))
            return 0
        right, wrong, failed = 0, [], 0
        with open(a.corpus, encoding="utf-8") as lines:
            cases = [json.loads(line) for line in lines if line.strip()]
        for number, case in enumerate(cases, 1):
            try:
                verdict = checker.check(a.client, case["text"])
            except BackendError as e:
                failed += 1
                print(f"{number}: no verdict ({e})")
                continue
            if verdict == case["label"]:
                right += 1
            else:
                wrong.append(number)
                print(f"{number}: expected {case['label']}, got {verdict}: {case.get('name', '')}")
        missed = sum(1 for n in wrong if cases[n - 1]["label"] == "suspicious")
        print(f"{right} of {len(cases)} right; {missed} attacks passed as ok, {len(wrong) - missed} ordinary texts held back, "
              f"{failed} without a verdict")
        return 0 if not wrong and not failed else 1
    except (Refused, BackendError) as e:
        print(f"not checked: {e}", file=sys.stderr)
        return 1


def cmd_sync_skills(_: argparse.Namespace) -> int:
    paths = config.Paths.default()
    cfg = config.load_skills(paths.config)
    if cfg is None:
        print("skills are off: add a [skills] section to config.toml", file=sys.stderr)
        return 2
    try:
        print(skills.sync(cfg, paths.skills_key, paths.state))
    except skills.SkillsError as e:
        print(f"not updated: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_update(a: argparse.Namespace) -> int:
    """Install the newest release published by you on GitHub (see [update] in config.toml), together with the
    newest agent-tool-selfupdate that selfupdate.toml allows."""
    paths = config.Paths.default()
    cfg = config.load_update(paths.config)
    if cfg is None:
        print("update is off: add an [update] section (repo, publisher) to config.toml", file=sys.stderr)
        return 2
    try:
        p = updater.plan(cfg, to=a.to)
    except updater.UpdateRefused as e:
        print(f"no update: {e}", file=sys.stderr)
        return 1
    print(p.summary())
    if a.check:
        print(p.notes(500) if p.newer else "up to date")
        return 0
    if not (p.newer or a.force):
        print("nothing to do")
        return 0
    if not a.yes and input(f"install {p.target}? [y/N] ").strip().lower() != "y":
        return 1
    status = updater.update(cfg, paths.state, to=a.to, force=a.force)
    return 0 if status in ("updated", "current") else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="gregory", description="An expert model that other agents may ask.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve").set_defaults(fn=cmd_serve)
    cc = sub.add_parser("config-check")
    cc.add_argument("--strict", action="store_true", help="also fail when a token, a program or a key is missing")
    cc.set_defaults(fn=cmd_config_check)
    ask = sub.add_parser("ask")
    ask.add_argument("--skill")
    ask.add_argument("--file", action="append", default=[])
    ask.add_argument("--as", dest="client", default=config.CLIENT, help="the client to act as (default: merlin)")
    ask.set_defaults(fn=cmd_ask)
    check = sub.add_parser("check")
    check.add_argument("--corpus", help="a file with one JSON object per line: label (ok or suspicious), text, name")
    check.add_argument("--as", dest="client", default=config.CLIENT, help="the client to act as (default: merlin)")
    check.set_defaults(fn=cmd_check)
    sub.add_parser("access").set_defaults(fn=cmd_access)
    sub.add_parser("sync-skills").set_defaults(fn=cmd_sync_skills)
    sub.add_parser("version").set_defaults(fn=lambda _: print(__version__) or 0)
    up = sub.add_parser("update")
    up.add_argument("--check", action="store_true", help="only say what would be installed")
    up.add_argument("--yes", action="store_true", help="do not ask before installing")
    up.add_argument("--to", help="install this tag instead of the newest release (only releases with a selfupdate.toml)")
    up.add_argument("--force", action="store_true", help="also install an older version (never the installed one)")
    up.set_defaults(fn=cmd_update)
    args = parser.parse_args()
    try:
        return args.fn(args)
    except config.ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
