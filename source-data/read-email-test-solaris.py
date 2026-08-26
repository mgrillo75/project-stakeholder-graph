import win32com.client
import pytz
from datetime import datetime

BODY_PREVIEW_CHARS = 500


# Convert pywintypes.datetime to string
def convert_to_string(dt):
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def print_email(email_data):
    body = email_data['body'].replace('\r\n', '\n').strip()
    if len(body) > BODY_PREVIEW_CHARS:
        body = body[:BODY_PREVIEW_CHARS].rstrip() + "\n... [truncated]"

    print("-" * 80)
    print(f"Subject : {email_data['subject']}")
    print(f"From    : {email_data['sender']}")
    print(f"To      : {email_data['receiver']}")
    print(f"Sent    : {email_data['sent_time']}")
    print(f"Received: {email_data['received_time']}")
    print(f"ID      : {email_data['email_id']}")
    print("Body:")
    print(body)
    print("-" * 80)


# Initialize Outlook
outlook_app = win32com.client.Dispatch("Outlook.Application")
outlook = outlook_app.GetNamespace("MAPI")

print(f"Outlook.Application.Version: {outlook_app.Version}")

inbox = outlook.GetDefaultFolder(6)
themessages = inbox.Items

cst_tz = pytz.timezone('America/Chicago')
now = datetime.now(cst_tz).replace(tzinfo=None)

print(f"Inbox path: {inbox.FolderPath} -> Items.Count = {themessages.Count}")

themessages.Sort("[ReceivedTime]", True)

total_messages = themessages.Count
message_count = 0
for index in range(1, total_messages + 1):
    try:
        message = themessages.Item(index)
        message_count += 1
        if message.Class == 43:
            try:
                email_date = message.ReceivedTime.astimezone(cst_tz).replace(tzinfo=None)
                print(f"Processing message {message_count}/{total_messages} from {email_date}")

                email_data = {
                    'email_id': message.EntryID,
                    'subject': message.Subject,
                    'body': message.Body if message.Body else "No body content available",
                    'sender': message.SenderEmailAddress,
                    'receiver': message.To,
                    'sent_time': convert_to_string(message.SentOn),
                    'received_time': convert_to_string(message.ReceivedTime),
                }

                print_email(email_data)
            except Exception as date_error:
                print(f"Error parsing message {message_count}: {date_error}")

    except Exception as e:
        print(f"Error processing message {message_count}: {e}")

print("Email processing completed.")
