"""Pulls mail out of the local Outlook profile via COM automation and dumps one
JSON file per message into raw/emails/ — the `raw/` acquisition step of plan §2.1.

This started from source-data/read-email-test-solaris.py (which just printed
message previews). It's extended here to:
  - resolve SMTP addresses for Exchange senders/recipients (not just display names)
  - capture Message-ID / In-Reply-To / References headers for thread reconstruction
    (plan §2.1's "Reconstruct threads via Message-ID/In-Reply-To/References")
  - walk an arbitrary folder path (not just the default Inbox) and optionally
    recurse into subfolders
  - write structured, idempotent output instead of printing

It never modifies the mailbox (read-only) and never talks to an LLM — it is
pure acquisition. Run it directly on a machine with Outlook installed and the
target profile open:

    python -m stakeholder_graph.sources.outlook_source --folder Inbox --since 2025-01-01
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime

from .. import paths

PR_SMTP_ADDRESS = "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"
PR_INTERNET_MESSAGE_ID = "http://schemas.microsoft.com/mapi/proptag/0x1035001E"
PR_IN_REPLY_TO_ID = "http://schemas.microsoft.com/mapi/proptag/0x1042001E"
PR_TRANSPORT_MESSAGE_HEADERS = "http://schemas.microsoft.com/mapi/proptag/0x007D001E"

OLMAIL_CLASS = 43
RECIPIENT_KIND = {1: "to", 2: "cc", 3: "bcc"}

_REFERENCES_RE = re.compile(r"<[^>]+>")


def _safe_prop(accessor, tag):
    try:
        val = accessor.GetProperty(tag)
        return val if val else None
    except Exception:
        return None


def resolve_smtp_address(mail_item, fallback_address, accessor_factory):
    """Exchange DNs show up in SenderEmailAddress for internal senders; prefer
    the real SMTP address when we can get one."""
    if fallback_address and "@" in fallback_address:
        return fallback_address
    try:
        sender = mail_item.Sender
        exch_user = sender.GetExchangeUser() if sender else None
        if exch_user and exch_user.PrimarySmtpAddress:
            return exch_user.PrimarySmtpAddress
    except Exception:
        pass
    return fallback_address


def recipient_smtp_address(recipient):
    address = recipient.Address
    if address and "@" in address:
        return address
    try:
        exch_user = recipient.AddressEntry.GetExchangeUser()
        if exch_user and exch_user.PrimarySmtpAddress:
            return exch_user.PrimarySmtpAddress
    except Exception:
        pass
    return address


def parse_references(header_value):
    if not header_value:
        return []
    return _REFERENCES_RE.findall(header_value)


def find_folder(outlook, folder_path):
    """`folder_path` like 'Inbox' or 'Inbox/ProjectX/Sub'. Falls back to the
    default Inbox (6) when the first segment isn't a recognized top-level name."""
    parts = [p for p in folder_path.split("/") if p]
    top_map = {
        "inbox": 6,
        "sent items": 5,
        "sent": 5,
        "drafts": 16,
        "deleted items": 3,
    }
    if parts and parts[0].strip().lower() in top_map:
        folder = outlook.GetDefaultFolder(top_map[parts[0].strip().lower()])
        parts = parts[1:]
    else:
        folder = outlook.GetDefaultFolder(6)
    for part in parts:
        folder = folder.Folders[part]
    return folder


def iter_folders(root_folder, recurse):
    yield root_folder
    if recurse:
        for sub in root_folder.Folders:
            yield from iter_folders(sub, recurse=True)


def convert_dt(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None


def extract_message(message, accessor_factory):
    accessor = accessor_factory(message)

    sender_address = resolve_smtp_address(message, message.SenderEmailAddress, accessor_factory)

    to_list, cc_list = [], []
    try:
        for recipient in message.Recipients:
            entry = {
                "name": recipient.Name,
                "email": recipient_smtp_address(recipient),
            }
            kind = RECIPIENT_KIND.get(recipient.Type, "to")
            (to_list if kind == "to" else cc_list if kind == "cc" else []).append(entry)
    except Exception:
        pass

    message_id = _safe_prop(accessor, PR_INTERNET_MESSAGE_ID)
    in_reply_to = _safe_prop(accessor, PR_IN_REPLY_TO_ID)
    headers = _safe_prop(accessor, PR_TRANSPORT_MESSAGE_HEADERS) or ""
    references_header = None
    for line in headers.splitlines():
        if line.lower().startswith("references:"):
            references_header = line.split(":", 1)[1].strip()
            break
    references = parse_references(references_header)

    return {
        "email_id": message.EntryID,
        "conversation_id": getattr(message, "ConversationID", None),
        "message_id": message_id,
        "in_reply_to": in_reply_to,
        "references": references,
        "subject": message.Subject or "",
        "body": message.Body if message.Body else "",
        "sender_name": message.SenderName,
        "sender_email": sender_address,
        "to": to_list,
        "cc": cc_list,
        "sent_time": convert_dt(message.SentOn),
        "received_time": convert_dt(message.ReceivedTime),
    }


def dump_folder(folder_path="Inbox", recurse=False, since=None, limit=None, overwrite=False, verbose=False):
    import win32com.client

    outlook_app = win32com.client.Dispatch("Outlook.Application")
    outlook = outlook_app.GetNamespace("MAPI")

    def accessor_factory(message):
        return message.PropertyAccessor

    root = find_folder(outlook, folder_path)
    paths.RAW_EMAILS_DIR.mkdir(parents=True, exist_ok=True)

    written, skipped, seen = 0, 0, 0
    for folder in iter_folders(root, recurse):
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        print(f"Folder: {folder.FolderPath} -> {items.Count} items")
        for index in range(1, items.Count + 1):
            if limit is not None and seen >= limit:
                break
            try:
                message = items.Item(index)
            except Exception as e:
                print(f"  skip (index error {index}): {e}")
                continue
            if message.Class != OLMAIL_CLASS:
                continue
            try:
                if since and message.ReceivedTime and message.ReceivedTime.replace(tzinfo=None) < since:
                    continue
                seen += 1
                out_path = paths.RAW_EMAILS_DIR / f"{re.sub(r'[^A-Za-z0-9_-]', '_', message.EntryID)}.json"
                if out_path.exists() and not overwrite:
                    skipped += 1
                    continue
                data = extract_message(message, accessor_factory)
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                written += 1
                if verbose:
                    print(f"  [{index}] {data['subject']!r} from {data['sender_email']}")
            except Exception as e:
                print(f"  Error processing message {index}: {e}")

    print(f"Done. {written} written, {skipped} already present, {seen} scanned.")
    return written


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--folder", default="Inbox", help="'Inbox', 'Sent Items', or 'Inbox/Sub/Folder'")
    ap.add_argument("--recurse", action="store_true", help="also walk subfolders")
    ap.add_argument("--since", default=None, help="only messages received on/after YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=None, help="stop after N matching messages (testing)")
    ap.add_argument("--overwrite", action="store_true", help="re-write files that already exist")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    since = datetime.strptime(args.since, "%Y-%m-%d") if args.since else None
    dump_folder(
        folder_path=args.folder,
        recurse=args.recurse,
        since=since,
        limit=args.limit,
        overwrite=args.overwrite,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    main()
