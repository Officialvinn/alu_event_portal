# Copyright (c) 2026, Alvin Njoroge and contributors
# For license information, please see license.txt
import frappe
from frappe.model.document import Document
from frappe.utils import today


class ClubJoinRequest(Document):
	def on_submit(self):
		club = frappe.get_doc ('Club', self.club_name)
		club.append('club_members', {
			'member': self.student_name,
			'date_joined': today()

		})

		club.total_members = len(club.club_members)

		club.save()