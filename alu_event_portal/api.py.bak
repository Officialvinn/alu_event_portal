import frappe
import datetime
import json
from frappe.utils import get_first_day, get_last_day

@frappe.whitelist(allow_guest=True)
def get_portal_stats():
    today = datetime.date.today()
    first_day = get_first_day(today)
    last_day = get_last_day(today)

    events_this_month = frappe.db.count('Campus Event', {
        'status': 'Approved',
        'event_date': ['between', [str(first_day), str(last_day)]]
    })

    active_clubs = frappe.db.count('Club', {'status': 'Active'})
    total_registrations = frappe.db.count('Attendee')

    return {
        'events_this_month': events_this_month,
        'active_clubs': active_clubs,
        'total_registrations': total_registrations
    }

@frappe.whitelist(allow_guest=True)
def save_push_subscription(subscription_data):
    try:
        subscription = json.loads(subscription_data) if isinstance(subscription_data, str) else subscription_data
        endpoint = subscription.get('endpoint', '')
        user = frappe.session.user

        # Check if subscription already exists
        existing = frappe.db.exists('Push Subscription', {'endpoint': endpoint})
        if existing:
            frappe.db.set_value('Push Subscription', existing, 'is_active', 1)
            frappe.db.commit()
            return {'status': 'updated'}

        # Create new subscription
        doc = frappe.get_doc({
            'doctype': 'Push Subscription',
            'user': user if user != 'Guest' else None,
            'subscription_data': json.dumps(subscription),
            'endpoint': endpoint,
            'is_active': 1
        })
        doc.insert(ignore_permissions=True)
        frappe.db.commit()
        return {'status': 'saved'}

    except Exception as e:
        frappe.log_error(f'Save push subscription failed: {str(e)}')
        return {'status': 'error', 'message': str(e)}

@frappe.whitelist(allow_guest=True)
def get_vapid_public_key():
    public_key = frappe.conf.get('vapid_public_key', '')
    # Convert hex to base64url for browser
    import base64
    try:
        key_bytes = bytes.fromhex(public_key)
        key_b64 = base64.urlsafe_b64encode(key_bytes).rstrip(b'=').decode('utf-8')
        return {'public_key': key_b64}
    except Exception:
        return {'public_key': public_key}

def send_push_notifications(title, body, url='/'):
    try:
        from pywebpush import webpush, WebPushException

        private_key = frappe.conf.get('vapid_private_key')
        vapid_email = frappe.conf.get('vapid_email', 'mailto:admin@alu.education')

        if not private_key:
            return

        # Format private key
        if not private_key.startswith('-----'):
            private_key = f"-----BEGIN PRIVATE KEY-----\n{private_key}\n-----END PRIVATE KEY-----"

        subscriptions = frappe.get_all('Push Subscription',
            filters={'is_active': 1},
            fields=['name', 'subscription_data']
        )

        for sub in subscriptions:
            try:
                subscription = json.loads(sub.subscription_data)
                webpush(
                    subscription_info=subscription,
                    data=json.dumps({
                        'title': title,
                        'body': body,
                        'url': url
                    }),
                    vapid_private_key=private_key,
                    vapid_claims={'sub': vapid_email}
                )
            except WebPushException as e:
                if '410' in str(e) or '404' in str(e):
                    # Subscription expired - deactivate it
                    frappe.db.set_value('Push Subscription', sub.name, 'is_active', 0)
                frappe.log_error(f'Push notification failed for {sub.name}: {str(e)}')

        frappe.db.commit()

    except Exception as e:
        frappe.log_error(f'Send push notifications failed: {str(e)}')
