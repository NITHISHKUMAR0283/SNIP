import unittest
from unittest.mock import Mock

from fastapi import HTTPException

from src.features.admin.router import _create_admin
from src.features.admin.schemas import AdminCreate


class AdminEmailDomainTests(unittest.TestCase):
    def test_personal_email_domains_cannot_create_a_workspace(self):
        personal_domains = ("gmail.com", "googlemail.com", "outlook.com", "yahoo.com")
        for domain in personal_domains:
            for field in ("email", "email_domain"):
                with self.subTest(domain=domain, field=field):
                    data = {
                        "tenant_name": "Example",
                        "email_domain": "company.example",
                        "user_name": "Admin",
                        "email": "admin@company.example",
                        "password": "secure-password",
                    }
                    if field == "email":
                        data["email"] = f"admin@{domain}"
                        data["email_domain"] = domain
                    else:
                        data["email_domain"] = domain

                    with self.assertRaises(HTTPException) as raised:
                        _create_admin(AdminCreate(**data), Mock())

                    self.assertEqual(raised.exception.status_code, 422)
                    self.assertIn("personal email providers", raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
