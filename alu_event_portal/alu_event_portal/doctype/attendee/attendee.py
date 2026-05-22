# Copyright (c) 2026, Alvin Njoroge and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime

class Attendee(Document):
    pass

@frappe.whitelist()
def register_for_event(event_name):
    user = frappe.session.user
    
    if user == 'Guest':
        frappe.throw('Please login to register for events', frappe.AuthenticationError)
    
    # Check if already registered
    existing = frappe.db.exists('Attendee', {
        'campus_event': event_name,
        'student': user
    })
    
    if existing:
        return {'status': 'already_registered', 'message': 'You are already registered for this event!'}
    
    # Check event capacity
    event = frappe.get_doc('Campus Event', event_name)
    venue = frappe.get_doc('Venue', event.venue)
    
    current_attendees = frappe.db.count('Attendee', {'campus_event': event_name})
    
    if venue.capacity and current_attendees >= venue.capacity:
        return {'status': 'full', 'message': 'Sorry this event is fully booked!'}
    
    # Register student
    attendee = frappe.get_doc({
        'doctype': 'Attendee',
        'campus_event': event_name,
        'student': user,
        'registration_date': now_datetime()
    })
    attendee.insert(ignore_permissions=True)
    frappe.db.commit()
    
    return {'status': 'success', 'message': 'Successfully registered for the event!'}
