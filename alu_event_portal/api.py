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
        return {'status': 'error', 'message': 'Could not save notification subscription'}

@frappe.whitelist(allow_guest=True)
def get_vapid_public_key():
    public_key = frappe.conf.get('vapid_public_key', '')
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
                    frappe.db.set_value('Push Subscription', sub.name, 'is_active', 0)
                frappe.log_error(f'Push notification failed for {sub.name}: {str(e)}')

        frappe.db.commit()

    except Exception as e:
        frappe.log_error(f'Send push notifications failed: {str(e)}')


@frappe.whitelist(allow_guest=True)
def get_user_context():
    """Return current user's email, roles, club, and GCal connection state."""
    user = frappe.session.user
    if user == 'Guest':
        return {'email': None, 'roles': [], 'club': None, 'google_calendar_connected': False}
    roles = frappe.get_roles(user)
    club = frappe.db.get_value('Club', {'club_leader': user}, 'name')
    gcal = bool(frappe.db.get_value('User', user, 'google_calendar_token'))
    return {'email': user, 'roles': roles, 'club': club, 'google_calendar_connected': gcal}


# ============================================================
# Self-signup with email verification
# ============================================================

ALLOWED_EMAIL_DOMAINS = ('@alustudent.com', '@alueducation.com', '@alvinn.tech')
VERIFICATION_TOKEN_EXPIRY_HOURS = 24
SIGNUP_RATE_LIMIT_PER_HOUR = 5
FRONTEND_BASE_URL = 'https://events.alvinn.tech'


def _is_allowed_email(email):
    """Domain restriction for signups."""
    if not email or '@' not in email:
        return False
    email_lower = email.lower().strip()
    return any(email_lower.endswith(d) for d in ALLOWED_EMAIL_DOMAINS)


def _send_verification_email(email, token, full_name):
    """Send the verification link via Frappe's sendmail (Brevo SMTP)."""
    verify_url = f'{FRONTEND_BASE_URL}/verify/{token}'
    subject = 'Verify your ALU Event Portal account'
    message = f"""
<p>Hi {frappe.utils.escape_html(full_name)},</p>

<p>Welcome to the ALU Campus Events Portal. To finish creating your account,
click the link below within 24 hours:</p>

<p><a href="{verify_url}">Verify my email and activate my account</a></p>

<p>If the link doesn't work, copy and paste this URL into your browser:</p>
<p>{verify_url}</p>

<p>If you didn't sign up, you can ignore this email — no account will be created.</p>

<p>— ALU Campus Events</p>
""".strip()

    frappe.sendmail(
        recipients=[email],
        subject=subject,
        message=message,
        now=True,
    )


@frappe.whitelist(allow_guest=True)
def signup(email, password, full_name, requesting_leader=0, requested_club=None):
    """Create a pending signup. Sends a verification email."""

    email = (email or '').strip().lower()
    full_name = (full_name or '').strip()

    if not email or not password or not full_name:
        frappe.throw('Please provide your email, password, and full name', frappe.ValidationError)

    if len(password) < 8:
        frappe.throw('Password must be at least 8 characters', frappe.ValidationError)

    if len(full_name) > 100:
        frappe.throw('Full name is too long', frappe.ValidationError)

    if not _is_allowed_email(email):
        frappe.throw('Sign up is restricted to ALU email addresses (@alustudent.com, @alueducation.com, @alvinn.tech)', frappe.ValidationError)

    requesting_leader = bool(int(requesting_leader or 0))
    if requesting_leader:
        if not requested_club:
            frappe.throw('Please select a club if you want to lead', frappe.ValidationError)
        if not frappe.db.exists('Club', requested_club):
            frappe.throw('The selected club does not exist', frappe.ValidationError)

    if frappe.db.exists('User', email):
        frappe.throw('This email is already registered. Please log in with your existing account', frappe.ValidationError)

    cache = frappe.cache()
    rate_key = f'signup_rate:{email}'
    attempts = int(cache.get_value(rate_key) or 0)
    if attempts >= SIGNUP_RATE_LIMIT_PER_HOUR:
        frappe.throw('Too many signup attempts. Please try again later', frappe.ValidationError)
    cache.set_value(rate_key, attempts + 1, expires_in_sec=3600)

    existing = frappe.get_all('Email Verification Token', filters={'email': email}, fields=['name'])
    for row in existing:
        frappe.delete_doc('Email Verification Token', row.name, force=True)

    import secrets
    from frappe.utils import add_to_date, now_datetime
    from passlib.hash import pbkdf2_sha256

    token = secrets.token_urlsafe(32)
    expires_at = add_to_date(now_datetime(), hours=VERIFICATION_TOKEN_EXPIRY_HOURS)
    password_hash = pbkdf2_sha256.hash(password)

    token_doc = frappe.get_doc({
        'doctype': 'Email Verification Token',
        'email': email,
        'token': token,
        'expires_at': expires_at,
        'password_hash': password_hash,
        'full_name': full_name,
        'requesting_leader': 1 if requesting_leader else 0,
        'requested_club': requested_club if requesting_leader else None,
    })
    token_doc.insert(ignore_permissions=True)
    frappe.db.commit()

    try:
        _send_verification_email(email, token, full_name)
    except Exception as e:
        frappe.delete_doc('Email Verification Token', token_doc.name, force=True)
        frappe.db.commit()
        # NOTE: log_error(message, title) — title must be <=140 chars or it throws
        # again and masks the real error as a 500. Keep the title short and fixed;
        # put the detail (which includes the email + exception) in the message.
        frappe.log_error(
            message=f'Signup email failed for {email}: {e}',
            title='Signup Email Failed',
        )
        frappe.throw(
            'We could not send a verification email right now. Please try again in a few minutes, or contact support if it persists.',
            frappe.ValidationError,
        )

    return {
        'ok': True,
        'message': 'Verification email sent. Please check your inbox (and spam folder) for the link',
    }


@frappe.whitelist(allow_guest=True)
def verify_email(token):
    """Consume a verification token and create the user."""

    if not token:
        frappe.throw('Verification link is invalid', frappe.ValidationError)

    from frappe.utils import now_datetime, get_datetime

    matches = frappe.get_all(
        'Email Verification Token',
        filters={'token': token},
        fields=['name', 'email', 'expires_at', 'password_hash', 'full_name', 'requesting_leader', 'requested_club'],
        limit_page_length=1,
    )
    if not matches:
        frappe.throw('This verification link is invalid or has already been used', frappe.ValidationError)

    row = matches[0]

    expires_at = get_datetime(row.expires_at)
    if now_datetime() > expires_at:
        frappe.delete_doc('Email Verification Token', row.name, force=True)
        frappe.db.commit()
        frappe.throw('This verification link has expired. Please sign up again', frappe.ValidationError)

    if frappe.db.exists('User', row.email):
        frappe.delete_doc('Email Verification Token', row.name, force=True)
        frappe.db.commit()
        return {
            'ok': True,
            'message': 'Your account already exists. You can log in now',
            'email': row.email,
        }

    first_name = row.full_name.split(' ')[0] if row.full_name else row.email.split('@')[0]
    last_name = ' '.join(row.full_name.split(' ')[1:]) if ' ' in row.full_name else ''

    user_doc = frappe.get_doc({
        'doctype': 'User',
        'email': row.email,
        'first_name': first_name,
        'last_name': last_name,
        'enabled': 1,
        'user_type': 'Website User',
        'send_welcome_email': 0,
        'roles': [{'role': 'Student'}],
    })
    user_doc.insert(ignore_permissions=True)

    frappe.db.sql(
        """INSERT INTO `__Auth` (doctype, name, fieldname, password, encrypted)
           VALUES ('User', %s, 'password', %s, 0)
           ON DUPLICATE KEY UPDATE password = %s""",
        (row.email, row.password_hash, row.password_hash),
    )

    if int(row.requesting_leader or 0) and row.requested_club:
        leader_req = frappe.get_doc({
            'doctype': 'Club Leader Request',
            'requesting_user': row.email,
            'requested_club': row.requested_club,
            'status': 'Pending',
            'requested_at': now_datetime(),
        })
        leader_req.insert(ignore_permissions=True)

    frappe.delete_doc('Email Verification Token', row.name, force=True)
    frappe.db.commit()

    return {
        'ok': True,
        'message': 'Your account has been activated. You can now log in',
        'email': row.email,
    }


# ============================================================
# Event Registration
# ============================================================

def _send_registration_confirmation(user_email, event):
    """Email a student the details of an event they just registered for."""
    from frappe.utils import formatdate, format_time
    try:
        date_str = formatdate(event.event_date, 'EEEE, d MMMM yyyy')
    except Exception:
        date_str = str(event.event_date)
    try:
        s = format_time(event.start_time) if getattr(event, 'start_time', None) else ''
        e = format_time(event.end_time) if getattr(event, 'end_time', None) else ''
        time_str = f'{s} - {e}' if s and e else s
    except Exception:
        time_str = ''
    venue = event.get('venue') or 'TBA'
    message = f"""
<p>Hi,</p>
<p>You're registered for <strong>{frappe.utils.escape_html(event.event_name)}</strong>. Details:</p>
<table cellpadding="6" style="font-size:14px;">
  <tr><td><strong>Date</strong></td><td>{date_str}</td></tr>
  <tr><td><strong>Time</strong></td><td>{time_str}</td></tr>
  <tr><td><strong>Venue</strong></td><td>{frappe.utils.escape_html(venue)}</td></tr>
</table>
<p>Manage your registration at <a href="https://events.alvinn.tech">events.alvinn.tech</a>.</p>
<p>— ALU Campus Events</p>
""".strip()
    frappe.sendmail(
        recipients=[user_email],
        subject=f"You're registered: {event.event_name}",
        message=message,
        now=True,
    )


@frappe.whitelist(allow_guest=False)
def register_for_event(event_name):
    """Register the current user for an event."""
    user = frappe.session.user

    if not frappe.db.exists('Campus Event', event_name):
        frappe.throw('Event not found', frappe.ValidationError)

    event = frappe.get_doc('Campus Event', event_name)

    if event.status != 'Approved':
        frappe.throw('This event is not open for registration', frappe.ValidationError)

    existing = frappe.get_all(
        'Event Registration',
        filters={'event': event_name, 'registrant': user, 'status': 'Registered'},
        limit_page_length=1,
    )

    if existing:
        frappe.throw('You are already registered for this event', frappe.ValidationError)

    registration = frappe.get_doc({
        'doctype': 'Event Registration',
        'event': event_name,
        'registrant': user,
        'registered_at': frappe.utils.now(),
        'status': 'Registered',
    })
    registration.insert(ignore_permissions=True)
    frappe.db.commit()

    # Send confirmation email (failure must not block registration)
    try:
        _send_registration_confirmation(user, event)
    except Exception as e:
        frappe.log_error(f'Confirmation email failed for {user}: {e}', 'Event Registration')

    # If the user already connected Google Calendar, add it automatically
    added_to_calendar = False
    if frappe.db.get_value('User', user, 'google_calendar_token'):
        try:
            _add_event_to_calendar_for_user(user, event, registration.name)
            added_to_calendar = True
        except Exception as e:
            frappe.log_error(f'Auto calendar add failed for {user}: {e}', 'Event Registration')

    return {
        'ok': True,
        'registration_name': registration.name,
        'added_to_calendar': added_to_calendar,
    }


@frappe.whitelist(allow_guest=False)
def cancel_registration(registration_name):
    """Cancel a student's event registration and remove its calendar event."""
    user = frappe.session.user

    if not frappe.db.exists('Event Registration', registration_name):
        frappe.throw('Registration not found', frappe.ValidationError)

    reg = frappe.get_doc('Event Registration', registration_name)

    if reg.registrant != user:
        frappe.throw('You can only cancel your own registrations', frappe.PermissionError)

    # Remove the linked Google Calendar event, if one exists
    removed_from_calendar = False
    gcal_id = reg.get('google_calendar_event_id')
    if gcal_id and frappe.db.get_value('User', user, 'google_calendar_token'):
        try:
            _delete_event_from_calendar_for_user(user, gcal_id)
            removed_from_calendar = True
            reg.google_calendar_event_id = ''
        except Exception as e:
            frappe.log_error(f'Calendar removal failed for {user}: {e}', 'Event Registration')

    reg.status = 'Cancelled'
    reg.save(ignore_permissions=True)
    frappe.db.commit()

    return {'ok': True, 'removed_from_calendar': removed_from_calendar}


@frappe.whitelist()
def get_event_registrations(event_name):
    """Get list of registrations for an event. Leaders and Student Life only."""
    if not frappe.db.exists('Campus Event', event_name):
        frappe.throw('Event not found', frappe.ValidationError)

    event = frappe.get_doc('Campus Event', event_name)
    user = frappe.session.user

    if not _is_student_life(user):
        club_leader = frappe.db.get_value('Club', {'club_leader': user}, 'name')
        if club_leader != event.organised_by:
            frappe.throw('You do not have permission to view these registrations', frappe.PermissionError)

    registrations = frappe.get_all(
        'Event Registration',
        filters={'event': event_name, 'status': 'Registered'},
        fields=['name', 'registrant', 'registered_at'],
        order_by='registered_at desc',
    )

    return registrations


@frappe.whitelist(allow_guest=False)
def get_my_registration(event_name):
    """Return the current user's active registration for an event, if any."""
    user = frappe.session.user
    reg = frappe.get_all(
        'Event Registration',
        filters={'event': event_name, 'registrant': user, 'status': 'Registered'},
        fields=['name'],
        limit_page_length=1,
    )
    if reg:
        return {'registered': True, 'registration_name': reg[0].name}
    return {'registered': False, 'registration_name': None}


# ============================================================
# Club Membership Requests
# ============================================================

@frappe.whitelist(allow_guest=False)
def request_club_membership(club_name):
    """Request to join a club."""
    user = frappe.session.user

    if not frappe.db.exists('Club', club_name):
        frappe.throw('Club not found', frappe.ValidationError)

    existing = frappe.get_all(
        'Club Membership Request',
        filters={'user': user, 'club': club_name, 'status': ['in', ['Pending', 'Approved']]},
        limit_page_length=1,
    )

    if existing:
        frappe.throw('You already have a pending or active membership request for this club', frappe.ValidationError)

    from frappe.utils import now_datetime
    request = frappe.get_doc({
        'doctype': 'Club Membership Request',
        'user': user,
        'club': club_name,
        'status': 'Pending',
        'requested_at': now_datetime(),
    })
    request.insert(ignore_permissions=True)
    frappe.db.commit()

    return {'ok': True, 'request_name': request.name}


@frappe.whitelist(allow_guest=False)
def cancel_membership_request(request_name):
    """Cancel a membership request."""
    user = frappe.session.user

    if not frappe.db.exists('Club Membership Request', request_name):
        frappe.throw('Request not found', frappe.ValidationError)

    req = frappe.get_doc('Club Membership Request', request_name)
    club_leader = frappe.db.get_value('Club', req.club, 'club_leader')

    if req.user != user and club_leader != user:
        frappe.throw('You do not have permission to cancel this request', frappe.PermissionError)

    if req.status != 'Pending':
        frappe.throw('You can only cancel pending requests', frappe.ValidationError)

    req.status = 'Rejected'
    req.save(ignore_permissions=True)
    frappe.db.commit()

    return {'ok': True}


@frappe.whitelist()
def get_membership_requests(club_name):
    """Get pending membership requests for a club. Leaders and Student Life only."""
    user = frappe.session.user

    if not frappe.db.exists('Club', club_name):
        frappe.throw('Club not found', frappe.ValidationError)

    club_leader = frappe.db.get_value('Club', club_name, 'club_leader')
    if club_leader != user and not _is_student_life(user):
        frappe.throw('You do not have permission to view these requests', frappe.PermissionError)

    requests = frappe.get_all(
        'Club Membership Request',
        filters={'club': club_name, 'status': 'Pending'},
        fields=['name', 'user', 'requested_at'],
        order_by='requested_at asc',
    )

    return requests


@frappe.whitelist()
def review_membership_request(request_name, decision, decision_notes=None):
    """Approve or reject a membership request. Leaders and Student Life only."""
    user = frappe.session.user

    if not frappe.db.exists('Club Membership Request', request_name):
        frappe.throw('Request not found', frappe.ValidationError)

    req = frappe.get_doc('Club Membership Request', request_name)
    club_leader = frappe.db.get_value('Club', req.club, 'club_leader')

    if club_leader != user and not _is_student_life(user):
        frappe.throw('You do not have permission to review this request', frappe.PermissionError)

    if req.status != 'Pending':
        frappe.throw(f'This request has already been {req.status.lower()}', frappe.ValidationError)

    if decision not in ('Approved', 'Rejected'):
        frappe.throw('Decision must be Approved or Rejected', frappe.ValidationError)

    from frappe.utils import now_datetime
    req.status = decision
    req.reviewed_by = user
    req.reviewed_at = now_datetime()
    req.decision_notes = decision_notes or ''
    req.save(ignore_permissions=True)
    frappe.db.commit()

    return {'ok': True, 'status': decision}


# ============================================================
# Club Leader Requests (Admin Review)
# ============================================================

def _is_student_life(user=None):
    """Check if user has Student Life role."""
    user = user or frappe.session.user
    roles = set(frappe.get_roles(user))
    return bool(roles & {'Student Life', 'System Manager', 'Administrator'})


@frappe.whitelist()
def get_leader_requests():
    """Get Club Leader Requests for Student Life review."""
    if not _is_student_life():
        frappe.throw('You do not have permission to view this', frappe.PermissionError)

    common_fields = ['name', 'requesting_user', 'requested_club', 'status', 'requested_at', 'reviewed_by', 'reviewed_at', 'decision_notes']

    pending = frappe.get_all(
        'Club Leader Request',
        filters={'status': 'Pending'},
        fields=common_fields,
        order_by='requested_at asc',
    )

    recent = frappe.get_all(
        'Club Leader Request',
        filters={'status': ['in', ['Approved', 'Rejected']]},
        fields=common_fields,
        order_by='reviewed_at desc',
        limit_page_length=20,
    )

    club_names = {r.requested_club for r in pending if r.requested_club}
    existing_leaders = {}
    if club_names:
        rows = frappe.get_all('Club', filters={'name': ['in', list(club_names)]}, fields=['name', 'club_leader'])
        existing_leaders = {row.name: row.club_leader for row in rows}

    for r in pending:
        r['existing_club_leader'] = existing_leaders.get(r.requested_club)

    return {'pending': pending, 'recent': recent}


@frappe.whitelist()
def review_leader_request(request_name, decision, decision_notes=None):
    """Approve or reject a Club Leader Request."""
    if not _is_student_life():
        frappe.throw('You do not have permission to review this', frappe.PermissionError)

    if decision not in ('Approved', 'Rejected'):
        frappe.throw('Decision must be Approved or Rejected', frappe.ValidationError)

    req = frappe.get_doc('Club Leader Request', request_name)
    if req.status != 'Pending':
        frappe.throw(f'This request has already been {req.status.lower()}', frappe.ValidationError)

    if not frappe.db.exists('User', req.requesting_user):
        frappe.throw('This user no longer exists', frappe.ValidationError)
    if not frappe.db.exists('Club', req.requested_club):
        frappe.throw('This club no longer exists', frappe.ValidationError)

    from frappe.utils import now_datetime
    req.status = decision
    req.reviewed_by = frappe.session.user
    req.reviewed_at = now_datetime()
    req.decision_notes = decision_notes or ''
    req.save(ignore_permissions=True)

    if decision == 'Approved':
        user = frappe.get_doc('User', req.requesting_user)
        has_leader_role = any(r.role == 'Club Leader' for r in user.roles)
        if not has_leader_role:
            user.append('roles', {'role': 'Club Leader'})
            user.save(ignore_permissions=True)

        frappe.db.set_value('Club', req.requested_club, 'club_leader', req.requesting_user)

        try:
            frappe.sendmail(
                recipients=[req.requesting_user],
                subject=f'You are now Club Leader for {req.requested_club}',
                message=f"""
<p>Hi,</p>
<p>Your request to lead <strong>{frappe.utils.escape_html(req.requested_club)}</strong> has been approved by ALU Student Life.</p>
<p>You can now create and manage events for the club. Log in at <a href="https://events.alvinn.tech">events.alvinn.tech</a> to get started.</p>
<p>— ALU Campus Events</p>
""".strip(),
                now=True,
            )
        except Exception as e:
            frappe.log_error(f'Leader approval email failed for {req.requesting_user}: {e}', 'Leader Request Email')

    frappe.db.commit()
    return {'ok': True, 'status': decision, 'request': req.name}


# ============================================================
# Google Calendar Integration
# ============================================================

GOOGLE_REDIRECT_URI = 'https://events.alvinn.tech/auth/google/callback'
GOOGLE_CAL_SCOPE = 'https://www.googleapis.com/auth/calendar.events'


def _google_client():
    cid = frappe.conf.get('google_client_id')
    secret = frappe.conf.get('google_client_secret')
    if not cid or not secret:
        frappe.throw('Google Calendar is not configured yet', frappe.ValidationError)
    return cid, secret


@frappe.whitelist(allow_guest=False)
def get_google_calendar_auth_url():
    """Build the Google OAuth consent URL for connecting a calendar."""
    from urllib.parse import urlencode
    cid, _ = _google_client()
    params = {
        'client_id': cid,
        'redirect_uri': GOOGLE_REDIRECT_URI,
        'response_type': 'code',
        'scope': GOOGLE_CAL_SCOPE,
        'access_type': 'offline',
        'prompt': 'consent',
        'include_granted_scopes': 'true',
        'login_hint': frappe.session.user,
    }
    return {'auth_url': 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode(params)}


@frappe.whitelist(allow_guest=False)
def handle_google_auth_callback(code):
    """Exchange the OAuth code for tokens and store them on the user."""
    import requests
    cid, secret = _google_client()
    user = frappe.session.user
    if user == 'Guest':
        frappe.throw('Please log in first', frappe.PermissionError)

    resp = requests.post('https://oauth2.googleapis.com/token', data={
        'client_id': cid,
        'client_secret': secret,
        'code': code,
        'grant_type': 'authorization_code',
        'redirect_uri': GOOGLE_REDIRECT_URI,
    }, timeout=15)

    if resp.status_code != 200:
        frappe.log_error(f'Google token exchange failed: {resp.text}', 'Google Calendar')
        frappe.throw('Could not connect Google Calendar. Please try again', frappe.ValidationError)

    data = resp.json()
    frappe.db.set_value('User', user, 'google_calendar_token', data.get('access_token'), update_modified=False)
    if data.get('refresh_token'):
        frappe.db.set_value('User', user, 'google_calendar_refresh_token', data.get('refresh_token'), update_modified=False)
    frappe.db.commit()
    return {'ok': True, 'message': 'Google Calendar connected'}


def _refresh_google_token(user):
    """Use the stored refresh token to obtain a fresh access token."""
    import requests
    cid, secret = _google_client()
    refresh = frappe.db.get_value('User', user, 'google_calendar_refresh_token')
    if not refresh:
        return None
    resp = requests.post('https://oauth2.googleapis.com/token', data={
        'client_id': cid,
        'client_secret': secret,
        'refresh_token': refresh,
        'grant_type': 'refresh_token',
    }, timeout=15)
    if resp.status_code != 200:
        frappe.log_error(f'Google token refresh failed: {resp.text}', 'Google Calendar')
        return None
    token = resp.json().get('access_token')
    if token:
        frappe.db.set_value('User', user, 'google_calendar_token', token, update_modified=False)
        frappe.db.commit()
    return token


@frappe.whitelist(allow_guest=False)
def add_event_to_google_calendar(event_name):
    """Add an approved Campus Event to the current user's Google Calendar."""
    user = frappe.session.user

    if not frappe.db.get_value('User', user, 'google_calendar_token'):
        frappe.throw('Please connect your Google Calendar first', frappe.ValidationError)

    if not frappe.db.exists('Campus Event', event_name):
        frappe.throw('Event not found', frappe.ValidationError)
    event = frappe.get_doc('Campus Event', event_name)

    reg = frappe.get_all(
        'Event Registration',
        filters={'event': event_name, 'registrant': user, 'status': 'Registered'},
        fields=['name'],
        limit_page_length=1,
    )
    registration_name = reg[0].name if reg else None

    _add_event_to_calendar_for_user(user, event, registration_name)
    return {'ok': True, 'message': 'Added to your Google Calendar'}


def _add_event_to_calendar_for_user(user, event, registration_name=None):
    """Core Google Calendar insert. Raises on failure; callers decide how to handle."""
    import requests
    import datetime as _dt
    from frappe.utils import get_datetime, get_time

    token = frappe.db.get_value('User', user, 'google_calendar_token')
    if not token:
        frappe.throw('Please connect your Google Calendar first', frappe.ValidationError)

    def _combine(d, t):
        base = get_datetime(str(d))
        if t is None:
            return base
        if isinstance(t, _dt.timedelta):
            return base + t
        tt = get_time(str(t))
        return base.replace(hour=tt.hour, minute=tt.minute, second=getattr(tt, 'second', 0))

    start_dt = _combine(event.event_date, getattr(event, 'start_time', None))
    if getattr(event, 'end_time', None):
        end_dt = _combine(event.event_date, event.end_time)
    else:
        end_dt = start_dt + _dt.timedelta(hours=1)

    body = {
        'summary': event.event_name,
        'description': event.get('description') or '',
        'location': event.get('venue') or '',
        'start': {'dateTime': start_dt.isoformat(), 'timeZone': 'Africa/Kigali'},
        'end': {'dateTime': end_dt.isoformat(), 'timeZone': 'Africa/Kigali'},
        'reminders': {
            'useDefault': False,
            'overrides': [
                {'method': 'email', 'minutes': 24 * 60},  # 1 day before
                {'method': 'popup', 'minutes': 60},        # 1 hour before
            ],
        },
    }

    def _insert(tok):
        return requests.post(
            'https://www.googleapis.com/calendar/v3/calendars/primary/events',
            headers={'Authorization': f'Bearer {tok}'},
            json=body,
            timeout=15,
        )

    r = _insert(token)
    if r.status_code == 401:
        token = _refresh_google_token(user)
        if not token:
            frappe.throw('Your Google Calendar connection expired. Please reconnect', frappe.ValidationError)
        r = _insert(token)

    if r.status_code not in (200, 201):
        frappe.log_error(f'GCal insert failed: {r.text}', 'Google Calendar')
        frappe.throw('Could not add the event to your Google Calendar', frappe.ValidationError)

    gcal_id = r.json().get('id')
    if registration_name and gcal_id:
        frappe.db.set_value('Event Registration', registration_name, 'google_calendar_event_id', gcal_id, update_modified=False)
        frappe.db.commit()

    return gcal_id


def _delete_event_from_calendar_for_user(user, gcal_event_id):
    """Delete a previously-added event from the user's Google Calendar."""
    import requests

    token = frappe.db.get_value('User', user, 'google_calendar_token')
    if not token:
        return False

    def _delete(tok):
        return requests.delete(
            f'https://www.googleapis.com/calendar/v3/calendars/primary/events/{gcal_event_id}',
            headers={'Authorization': f'Bearer {tok}'},
            timeout=15,
        )

    r = _delete(token)
    if r.status_code == 401:
        token = _refresh_google_token(user)
        if not token:
            return False
        r = _delete(token)

    # 200/204 = deleted; 404/410 = already gone (treat as success)
    if r.status_code in (200, 204, 404, 410):
        return True

    frappe.log_error(f'GCal delete failed: {r.text}', 'Google Calendar')
    raise Exception(f'Calendar delete returned {r.status_code}')


# ============================================================
# AI Poster Generation (Claude writes HTML -> rendered to PNG)
# ============================================================

POSTER_COOLDOWN_SECONDS = 10


def _anthropic_key():
    key = frappe.conf.get('anthropic_api_key') or frappe.conf.get('claude_api_key')
    if not key:
        frappe.throw('Poster generation is not configured (missing Anthropic API key)', frappe.ValidationError)
    return key


def _can_edit_event(event):
    user = frappe.session.user
    if _is_student_life(user):
        return True
    leader = frappe.db.get_value('Club', event.organised_by, 'club_leader') if event.organised_by else None
    return leader == user


def _strip_html_fences(text):
    """Remove ```html ... ``` fences if Claude wrapped the output."""
    t = (text or '').strip()
    if t.startswith('```'):
        nl = t.find('\n')
        if nl != -1:
            t = t[nl + 1:]
        if t.rstrip().endswith('```'):
            t = t.rstrip()[:-3]
    return t.strip()


def _render_html_to_png(html, out_path):
    """Render a self-contained HTML string to a PNG via wkhtmltoimage.

    Uses subprocess directly (not imgkit) to avoid the stdout broken-pipe
    issue that the old template generator hit inside background jobs.
    """
    import subprocess
    import shutil
    import tempfile
    import os

    binpath = shutil.which('wkhtmltoimage') or '/usr/bin/wkhtmltoimage'
    with tempfile.NamedTemporaryFile('w', suffix='.html', delete=False, encoding='utf-8') as f:
        f.write(html)
        in_path = f.name
    try:
        proc = subprocess.run(
            [binpath, '--width', '1080', '--height', '1080',
             '--enable-local-file-access', in_path, out_path],
            capture_output=True, timeout=60,
        )
        if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            err = proc.stderr.decode('utf-8', 'ignore')[:500] if proc.stderr else ''
            raise Exception(f'wkhtmltoimage produced no output: {err}')
    finally:
        try:
            os.unlink(in_path)
        except Exception:
            pass


@frappe.whitelist(allow_guest=False)
def generate_ai_poster(event_name, design_brief=None):
    """Generate a custom event poster: Claude writes the HTML, we render it to PNG.

    Driven entirely by the organiser's free-text brief + the event details, so
    every poster is unique. Replaces the old fixed-template generator.
    """
    import requests
    import tempfile
    import os
    from frappe.utils import formatdate, format_time

    if not frappe.db.exists('Campus Event', event_name):
        frappe.throw('Event not found', frappe.ValidationError)
    event = frappe.get_doc('Campus Event', event_name)

    if not _can_edit_event(event):
        frappe.throw('You do not have permission to edit this event', frappe.PermissionError)

    # Light cooldown to prevent accidental double-spend
    cache = frappe.cache()
    ck = f'poster_cooldown:{frappe.session.user}:{event_name}'
    if cache.get_value(ck):
        frappe.throw('Please wait a few seconds before generating again', frappe.ValidationError)
    cache.set_value(ck, '1', expires_in_sec=POSTER_COOLDOWN_SECONDS)

    api_key = _anthropic_key()
    model = frappe.conf.get('claude_model') or 'claude-sonnet-4-6'

    try:
        date_str = formatdate(event.event_date, 'EEEE, d MMMM yyyy')
    except Exception:
        date_str = str(event.event_date)
    try:
        s = format_time(event.start_time) if getattr(event, 'start_time', None) else ''
        e = format_time(event.end_time) if getattr(event, 'end_time', None) else ''
        time_str = f'{s} - {e}' if s and e else s
    except Exception:
        time_str = ''
    venue = event.get('venue') or ''
    club = event.get('organised_by') or ''
    brief = (design_brief or '').strip() or "Clean, modern, eye-catching. Designer's choice."

    prompt = f"""You are a graphic designer creating ONE square event poster as a single self-contained HTML document.

EVENT DETAILS (use this exact text, spelled exactly as written):
- Title: {event.event_name}
- Date: {date_str}
- Time: {time_str}
- Venue: {venue}
- Organised by: {club}

DESIGN BRIEF FROM THE ORGANISER:
{brief}

REQUIREMENTS:
- Output a COMPLETE HTML document. The <body> and a .poster container must both be exactly 1080px by 1080px with overflow hidden.
- ALL styling inline in a single <style> tag. No external fonts, images, scripts, or URLs of any kind - it must render fully offline.
- Use only common system fonts (Arial, Helvetica, Georgia, Times New Roman, sans-serif).
- The title, date, time, and venue must be clearly legible and spelled exactly as given above.
- Be visually striking and match the brief's vibe. Use CSS gradients, shapes, and layout for decoration - never images.
- Return ONLY the HTML. No markdown code fences, no explanation, no commentary."""

    resp = requests.post(
        'https://api.anthropic.com/v1/messages',
        headers={
            'x-api-key': api_key,
            'anthropic-version': '2023-06-01',
            'content-type': 'application/json',
        },
        json={
            'model': model,
            'max_tokens': 4000,
            'messages': [{'role': 'user', 'content': prompt}],
        },
        timeout=90,
    )

    if resp.status_code != 200:
        frappe.log_error(f'Claude poster API failed: {resp.text}', 'AI Poster')
        frappe.throw('Could not generate the poster. Please try again', frappe.ValidationError)

    data = resp.json()
    parts = [b.get('text', '') for b in data.get('content', []) if b.get('type') == 'text']
    html = _strip_html_fences(''.join(parts))
    if '<html' not in html.lower() and '<body' not in html.lower():
        frappe.log_error(f'Claude returned non-HTML: {html[:500]}', 'AI Poster')
        frappe.throw('Could not generate a valid poster. Please adjust your description and try again', frappe.ValidationError)

    out_path = os.path.join(tempfile.gettempdir(), f'poster_{frappe.generate_hash(length=8)}.png')
    try:
        _render_html_to_png(html, out_path)
        with open(out_path, 'rb') as f:
            content = f.read()
    finally:
        try:
            os.unlink(out_path)
        except Exception:
            pass

    # Remove previously attached posters for this event to keep storage tidy
    for old in frappe.get_all('File', filters={
        'attached_to_doctype': 'Campus Event',
        'attached_to_name': event_name,
        'attached_to_field': 'event_poster',
    }, fields=['name']):
        try:
            frappe.delete_doc('File', old.name, force=True, ignore_permissions=True)
        except Exception:
            pass

    file_doc = frappe.get_doc({
        'doctype': 'File',
        'file_name': f'{event_name}_poster.png'.replace('/', '-'),
        'attached_to_doctype': 'Campus Event',
        'attached_to_name': event_name,
        'attached_to_field': 'event_poster',
        'is_private': 0,
        'content': content,
    })
    file_doc.save(ignore_permissions=True)

    frappe.db.set_value('Campus Event', event_name, 'event_poster', file_doc.file_url)
    frappe.db.commit()

    return {'ok': True, 'poster_url': file_doc.file_url}


# ============================================================
# Student Life Dashboard (aggregate analytics)
# ============================================================

@frappe.whitelist()
def get_admin_dashboard():
    """Aggregate metrics for the Student Life dashboard. Student Life only."""
    if not _is_student_life():
        frappe.throw('You do not have permission to view this', frappe.PermissionError)

    from frappe.utils import getdate, add_days
    today = getdate()

    # ---- Platform totals ----
    total_users = frappe.db.count('User', {'user_type': 'Website User', 'enabled': 1})
    total_events = frappe.db.count('Campus Event')
    approved_events = frappe.db.count('Campus Event', {'status': 'Approved'})
    total_registrations = frappe.db.count('Event Registration', {'status': 'Registered'})
    active_clubs = frappe.db.count('Club', {'status': 'Active'})

    # ---- Pending approvals (actionable) ----
    pending_events = frappe.db.count('Campus Event', {'status': 'Pending'})
    pending_leader_requests = frappe.db.count('Club Leader Request', {'status': 'Pending'})

    # ---- Upcoming vs past (approved only) ----
    upcoming_events = frappe.db.count('Campus Event', {'status': 'Approved', 'event_date': ['>=', str(today)]})
    past_events = frappe.db.count('Campus Event', {'status': 'Approved', 'event_date': ['<', str(today)]})

    # ---- Registration counts per event ----
    regs = frappe.get_all('Event Registration', filters={'status': 'Registered'}, fields=['event'])
    reg_count_by_event = {}
    for r in regs:
        reg_count_by_event[r.event] = reg_count_by_event.get(r.event, 0) + 1

    # ---- Approved events with club + date ----
    events = frappe.get_all(
        'Campus Event',
        filters={'status': 'Approved'},
        fields=['name', 'event_name', 'organised_by', 'event_date'],
    )

    # ---- Per-club activity (ranked) ----
    club_stats = {}
    for e in events:
        club = e.organised_by or 'Unassigned'
        s = club_stats.setdefault(club, {'club': club, 'events': 0, 'registrations': 0})
        s['events'] += 1
        s['registrations'] += reg_count_by_event.get(e.name, 0)
    club_activity = sorted(
        club_stats.values(),
        key=lambda x: (x['events'], x['registrations']),
        reverse=True,
    )

    # ---- Events needing attention: upcoming with zero registrations ----
    needs_attention = []
    for e in events:
        if str(e.event_date) >= str(today) and reg_count_by_event.get(e.name, 0) == 0:
            needs_attention.append({
                'name': e.name,
                'event_name': e.event_name,
                'club': e.organised_by,
                'event_date': str(e.event_date),
            })

    # ---- Registration trend: last 30 days, zero-filled ----
    start = add_days(today, -29)
    trend_rows = frappe.db.sql(
        """
        SELECT DATE(registered_at) AS d, COUNT(*) AS c
        FROM `tabEvent Registration`
        WHERE status = 'Registered' AND DATE(registered_at) >= %s
        GROUP BY DATE(registered_at)
        ORDER BY d ASC
        """,
        (str(start),),
        as_dict=True,
    )
    counts_by_day = {str(row['d']): row['c'] for row in trend_rows}
    trend = []
    for i in range(30):
        day = add_days(start, i)
        trend.append({'date': str(day), 'count': counts_by_day.get(str(day), 0)})

    # ---- Recent activity ----
    recent_signups = frappe.get_all(
        'User',
        filters={'user_type': 'Website User'},
        fields=['name as email', 'full_name', 'creation'],
        order_by='creation desc', limit_page_length=5,
    )
    recent_events = frappe.get_all(
        'Campus Event',
        fields=['name', 'event_name', 'organised_by', 'status', 'creation'],
        order_by='creation desc', limit_page_length=5,
    )
    recent_registrations = frappe.get_all(
        'Event Registration',
        filters={'status': 'Registered'},
        fields=['name', 'event', 'registrant', 'registered_at'],
        order_by='registered_at desc', limit_page_length=5,
    )

    return {
        'totals': {
            'users': total_users,
            'events': total_events,
            'approved_events': approved_events,
            'registrations': total_registrations,
            'active_clubs': active_clubs,
        },
        'pending': {
            'events': pending_events,
            'leader_requests': pending_leader_requests,
        },
        'events_split': {
            'upcoming': upcoming_events,
            'past': past_events,
        },
        'club_activity': club_activity,
        'needs_attention': needs_attention,
        'registration_trend': trend,
        'recent': {
            'signups': recent_signups,
            'events': recent_events,
            'registrations': recent_registrations,
        },
    }


@frappe.whitelist()
def get_all_registrations():
    """All active registrations across every event. Student Life only.

    Powers the inline 'Registrations' drill-down on the analytics page.
    Event-centric (who is attending what) — not a per-student attendance profile.
    """
    if not _is_student_life():
        frappe.throw('You do not have permission to view this', frappe.PermissionError)

    return frappe.get_all(
        'Event Registration',
        filters={'status': 'Registered'},
        fields=['name', 'event', 'registrant', 'registered_at'],
        order_by='registered_at desc',
    )


# ============================================================
# Club Leader Dashboard (club-scoped analytics)
# ============================================================

@frappe.whitelist()
def get_club_dashboard(club_name=None):
    """Club-scoped dashboard for a club leader (or Student Life).

    Shows the club's events with registration counts, members, and pending
    join requests. Leader sees only their own club; Student Life may pass any
    club_name.
    """
    user = frappe.session.user

    if not club_name:
        club_name = frappe.db.get_value('Club', {'club_leader': user}, 'name')
        if not club_name:
            frappe.throw('You do not lead a club', frappe.PermissionError)

    if not frappe.db.exists('Club', club_name):
        frappe.throw('Club not found', frappe.ValidationError)

    club_leader = frappe.db.get_value('Club', club_name, 'club_leader')
    if club_leader != user and not _is_student_life(user):
        frappe.throw('You do not have permission to view this club', frappe.PermissionError)

    from frappe.utils import getdate
    today = getdate()

    events = frappe.get_all(
        'Campus Event',
        filters={'organised_by': club_name},
        fields=['name', 'event_name', 'event_date', 'start_time', 'end_time', 'venue', 'status'],
        order_by='event_date desc',
    )

    event_names = [e.name for e in events]
    reg_count_by_event = {}
    if event_names:
        regs = frappe.get_all(
            'Event Registration',
            filters={'event': ['in', event_names], 'status': 'Registered'},
            fields=['event'],
        )
        for r in regs:
            reg_count_by_event[r.event] = reg_count_by_event.get(r.event, 0) + 1

    events_out = []
    total_registrations = 0
    upcoming = 0
    past = 0
    for e in events:
        c = reg_count_by_event.get(e.name, 0)
        total_registrations += c
        is_upcoming = str(e.event_date) >= str(today)
        if e.status == 'Approved':
            if is_upcoming:
                upcoming += 1
            else:
                past += 1
        events_out.append({
            'name': e.name,
            'event_name': e.event_name,
            'event_date': str(e.event_date),
            'status': e.status,
            'registrations': c,
            'upcoming': is_upcoming,
        })

    members = frappe.get_all(
        'Club Membership Request',
        filters={'club': club_name, 'status': 'Approved'},
        fields=['user', 'reviewed_at'],
        order_by='reviewed_at desc',
    )

    pending_requests = frappe.get_all(
        'Club Membership Request',
        filters={'club': club_name, 'status': 'Pending'},
        fields=['name', 'user', 'requested_at'],
        order_by='requested_at asc',
    )

    return {
        'club': club_name,
        'totals': {
            'events': len(events),
            'approved_upcoming': upcoming,
            'approved_past': past,
            'registrations': total_registrations,
            'members': len(members),
            'pending_requests': len(pending_requests),
        },
        'events': events_out,
        'members': members,
        'pending_requests': pending_requests,
    }