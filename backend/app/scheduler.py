"""Background checks for task reminders and overdue tasks (runs every minute while the API is up).

- Reminder: when a task's reminder time is reached, the owner gets a bell reminder and an email (once).
            This covers follow-ups, demo reminders ("Conduct demo", "Prepare for demo") and close-date reminders.
- Overdue:  once a day, the owner of each open task that is past its due date gets a bell reminder. No email: overdue
            tasks are on the bell and in Tasks (Overdue), and daily overdue emails were too many.
- Demos:    "Conduct demo" and "Prepare for demo" are reminded before the demo only. Once the demo time has passed the
            task shows as overdue in Tasks, but no more bell reminders or emails are sent (DEMO_TASKS).
- Deleted Leads: a deleted lead's copy is deleted for good after 90 days (app/routers/deleted_leads.py).
Reminders stay on the bell until the task is done (see GET /api/notifications).
No reminder or email is sent because a lead or opportunity has stayed at its stage without updates: the
"No Activity (3+ Days)" list views show those records (app/idle_reminders.py) and send nothing.
"""
import asyncio
import logging
import os
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import logs
from app.constants import AUTO_TASKS, DEMO_PREP_TASK
from app.models import Notification, Task
from app.routers.deleted_leads import purge_expired
from app.services import log_activity, notify, now, record_link, start_of_today

log = logging.getLogger("crm.scheduler")
DEMO_TASKS = (AUTO_TASKS["Demo"][0], DEMO_PREP_TASK)  # reminded before the demo, silent once it has passed


def run_checks(db: Session) -> dict:
    current = now()
    reminders = db.scalars(
        select(Task).where(Task.status == "Open", Task.reminder_at.is_not(None),
                           Task.reminder_at <= current, Task.reminder_sent.is_(False))
    ).all()
    for task in reminders:
        if task.title in DEMO_TASKS and task.due_date < current:
            task.reminder_sent = True  # the demo is past (e.g. the server was off at reminder time): no reminder now
            continue
        message = f"{task.title} is due {task.due_date:%d %b %Y %I:%M %p}."
        if task.description:
            message += f"\n{task.description}"
        notify(db, task.owner_id, "Task reminder", message, kind="reminder",
               task_id=task.id, link=record_link(lead_id=task.lead_id, opportunity_id=task.opportunity_id))
        task.reminder_sent = True

    today = start_of_today()
    overdue = db.scalars(select(Task).where(Task.status == "Open", Task.due_date < today,
                                            Task.title.not_in(DEMO_TASKS))).all()  # a past demo: overdue, no emails
    sent_today = set(db.scalars(
        select(Notification.task_id).where(Notification.title == "Task overdue", Notification.created_at >= today)
    ).all())
    count = 0
    for task in overdue:
        if task.id in sent_today:
            continue
        days = (today.date() - task.due_date.date()).days
        notify(db, task.owner_id, "Task overdue",
               f"{task.title} was due {task.due_date:%d %b %Y} ({days} day{'s' if days != 1 else ''} ago).",
               task_id=task.id, link=record_link(lead_id=task.lead_id, opportunity_id=task.opportunity_id), kind="reminder",
               email=False)  # the bell only: no automatic emails for overdue tasks
        count += 1
    expired = purge_expired(db)
    if expired:  # automatic: System
        log_activity(db, None, "Deleted leads removed for good", f"{expired} lead(s)", "Kept 90 days in Deleted Leads")
    db.commit()
    if expired:
        log.info("Deleted Leads older than 90 days removed for good: %s", expired)
    return {"reminders": len(reminders), "overdue": count}


async def loop(session_factory) -> None:
    interval = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))
    failures = logs.FailureLog(log, "reminder_check")
    while True:
        with logs.job_id("sched"):  # each round's lines share one ID
            try:
                def work():
                    with session_factory() as db:
                        return run_checks(db)
                started = time.monotonic()
                result = await asyncio.to_thread(work)
                failures.succeeded()
                if any(result.values()):
                    log.info("reminder check reminders=%d overdue=%d duration_ms=%d", result["reminders"],
                             result["overdue"], (time.monotonic() - started) * 1000)
            except Exception as exc:  # keep the loop alive; the next run tries again
                failures.failed(exc)
        await asyncio.sleep(interval)
