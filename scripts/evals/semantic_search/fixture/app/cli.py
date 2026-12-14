"""Command line entry point: `taskhub add|list|done|sync`."""
import argparse
import sys
from datetime import datetime

from .config import load_config
from .models import Task, parse_due


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="taskhub")
    sub = p.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="create a task")
    add.add_argument("title")
    add.add_argument("--due", default="")
    add.add_argument("--tag", action="append", default=[])
    sub.add_parser("list", help="show open tasks")
    done = sub.add_parser("done", help="mark a task as finished")
    done.add_argument("task_id")
    sub.add_parser("sync", help="synchronise with the server now")
    return p


def main(argv=None, db=None, scheduler=None) -> int:
    args = build_parser().parse_args(argv)
    load_config()
    if args.command == "add":
        task = Task(id=db.new_id(), title=args.title, due=parse_due(args.due, datetime.now()), tags=args.tag)
        db.save(task, dirty=True)
        print(f"added {task.id}")
    elif args.command == "list":
        for t in db.open_tasks():
            print(f"{t.id}  {t.title}  {t.due or ''}")
    elif args.command == "done":
        task = db.get(args.task_id)
        task.done = True
        db.save(task, dirty=True)
    elif args.command == "sync":
        print(f"synced {scheduler.sync_once()} tasks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
