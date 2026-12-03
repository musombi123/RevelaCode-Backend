import time
import unittest
from unittest.mock import patch

from flask import Flask
from werkzeug.security import generate_password_hash

from backend import auth_gate as auth
from backend import mfa_routes as mfa


class TotpMfaIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(auth.auth_bp)
        self.app.register_blueprint(mfa.mfa_bp)
        self.client = self.app.test_client()

        self.user = {
            "_id": "mfa-test-user",
            "contact": "mfa-test@example.test",
            "full_name": "MFA Test User",
            "password": generate_password_hash("correct horse battery staple"),
            "role": "user",
            "roles": ["user"],
            "verified": True,
            "mfa_enabled": False,
        }
        self.users = {self.user["contact"]: self.user}
        auth.MONGO_AVAILABLE = False
        auth.load_users_file = lambda: self.users
        auth.get_user_from_file = lambda contact: self.users.get(contact)
        auth.save_user_to_file = lambda user: self.users.__setitem__(user["contact"], user)
        self.access_token = auth.create_access_token(self.user)
        self.headers = {"Authorization": f"Bearer {self.access_token}"}
        self.app.add_url_rule(
            "/api/private-test",
            "private_test",
            lambda: {"success": True},
        )

    def test_totp_enrollment_login_challenge_and_replay_protection(self):
        status = self.client.get("/api/auth/mfa/status", headers=self.headers)
        self.assertEqual(status.status_code, 200, status.get_json())
        self.assertFalse(status.get_json()["enabled"])

        setup = self.client.post(
            "/api/auth/mfa/setup",
            headers=self.headers,
            json={"password": "correct horse battery staple"},
        )
        self.assertEqual(setup.status_code, 200, setup.get_json())
        secret = setup.get_json()["secret"]
        self.assertTrue(secret)
        self.assertTrue(setup.get_json()["otpauth_uri"].startswith("otpauth://totp/"))

        enabled = self.client.post(
            "/api/auth/mfa/enable",
            headers=self.headers,
            json={"code": mfa._totp_at(secret)},
        )
        self.assertEqual(enabled.status_code, 200, enabled.get_json())
        recovery_codes = enabled.get_json()["recovery_codes"]
        self.assertEqual(len(recovery_codes), 10)
        self.assertTrue(self.user["mfa_enabled"])
        self.assertIn(mfa._recovery_hash(recovery_codes[0]), self.user["mfa_recovery_code_hashes"])

        # A token issued before enrollment must not authorize protected APIs.
        old_session = self.client.get("/api/private-test", headers=self.headers)
        self.assertEqual(old_session.status_code, 401, old_session.get_json())
        self.assertEqual(old_session.get_json()["code"], "mfa_required")

        login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertEqual(login.status_code, 200, login.get_json())
        challenge = login.get_json()
        self.assertTrue(challenge["mfa_required"])
        self.assertIn("challenge_token", challenge)
        self.assertNotIn("access_token", challenge)

        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": challenge["challenge_token"],
                "code": mfa._totp_at(secret),
            },
        )
        self.assertEqual(verified.status_code, 200, verified.get_json())
        self.assertTrue(verified.get_json()["mfa_verified"])
        self.assertTrue(verified.get_json()["access_token"])
        claims = auth.jwt.decode(
            verified.get_json()["access_token"],
            auth.JWT_SECRET,
            algorithms=[auth.JWT_ALGORITHM],
        )
        self.assertTrue(claims["mfa_verified"])
        new_headers = {"Authorization": "Bearer " + verified.get_json()["access_token"]}
        valid_session = self.client.get("/api/private-test", headers=new_headers)
        self.assertEqual(valid_session.status_code, 200, valid_session.get_json())

        replay = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": challenge["challenge_token"],
                "code": mfa._totp_at(secret),
            },
        )
        self.assertEqual(replay.status_code, 401, replay.get_json())

    def test_authenticator_totp_accepts_standard_codes_and_clock_window(self):
        secret = mfa._new_secret()
        fixed_time = 1_700_000_000

        with patch("backend.mfa_routes.time.time", return_value=fixed_time):
            current_code = mfa._totp_at(secret, fixed_time)
            previous_code = mfa._totp_at(secret, fixed_time - mfa.TOTP_PERIOD_SECONDS)
            next_code = mfa._totp_at(secret, fixed_time + mfa.TOTP_PERIOD_SECONDS)

            self.assertTrue(mfa._verify_totp(secret, current_code))
            self.assertTrue(mfa._verify_totp(secret, previous_code))
            self.assertTrue(mfa._verify_totp(secret, next_code))
            self.assertTrue(mfa._verify_totp(secret, current_code[:3] + "-" + current_code[3:]))
            self.assertTrue(mfa._verify_totp(secret, " " + current_code + " "))

            self.assertFalse(mfa._verify_totp(secret, "12345"))
            self.assertFalse(mfa._verify_totp(secret, "12x456"))
            self.assertFalse(mfa._verify_totp("not-a-base32-secret", current_code))

    def test_totp_setup_uri_declares_authenticator_compatible_parameters(self):
        secret = mfa._new_secret()
        uri = mfa._make_otpauth_uri(self.user, secret)

        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn("algorithm=SHA1", uri)
        self.assertIn("digits=6", uri)
        self.assertIn("period=30", uri)
        self.assertIn("secret=" + secret, uri)


    def test_recovery_codes_are_single_use(self):
        secret = mfa._new_secret()
        visible_codes, stored_hashes = mfa._new_recovery_codes()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": stored_hashes,
        })

        first_login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertTrue(first_login.get_json()["mfa_required"])
        first_verify = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": first_login.get_json()["challenge_token"],
                "code": visible_codes[0],
            },
        )
        self.assertEqual(first_verify.status_code, 200, first_verify.get_json())
        self.assertNotIn(mfa._recovery_hash(visible_codes[0]), self.user["mfa_recovery_code_hashes"])

        self.client.delete_cookie("revela_trusted_device", path="/api/")
        second_login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertTrue(second_login.get_json()["mfa_required"])
        reused = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": second_login.get_json()["challenge_token"],
                "code": visible_codes[0],
            },
        )
        self.assertEqual(reused.status_code, 401, reused.get_json())

    def test_privileged_login_requires_authenticator_enrollment_before_access(self):
        self.user["role"] = "admin"
        self.user["roles"] = ["admin"]
        self.user["mfa_enabled"] = False
        login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertEqual(login.status_code, 200, login.get_json())
        payload = login.get_json()
        self.assertTrue(payload.get("mfa_required"))
        self.assertTrue(payload.get("mfa_setup_required"))
        self.assertIn("challenge_token", payload)
        self.assertNotIn("access_token", payload)

        setup = self.client.post(
            "/api/auth/mfa/setup",
            json={"challenge_token": payload["challenge_token"]},
        )
        self.assertEqual(setup.status_code, 200, setup.get_json())
        secret = setup.get_json()["secret"]

        enabled = self.client.post(
            "/api/auth/mfa/enable",
            json={
                "challenge_token": payload["challenge_token"],
                "code": mfa._totp_at(secret),
            },
        )
        self.assertEqual(enabled.status_code, 200, enabled.get_json())
        self.assertTrue(enabled.get_json()["enabled"])
        self.assertTrue(enabled.get_json()["sign_in_again"])
        self.assertIsNone(enabled.get_json()["access_token"])

        second_login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertEqual(second_login.status_code, 200, second_login.get_json())
        self.assertTrue(second_login.get_json()["mfa_required"])
        self.assertFalse(second_login.get_json()["mfa_setup_required"])
        self.assertNotIn("access_token", second_login.get_json())

        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": second_login.get_json()["challenge_token"],
                "code": mfa._totp_at(secret),
            },
        )
        self.assertEqual(verified.status_code, 200, verified.get_json())
        self.assertTrue(verified.get_json()["mfa_verified"])
        admin_headers = {"Authorization": "Bearer " + verified.get_json()["access_token"]}
        protected = self.client.get("/api/private-test", headers=admin_headers)
        self.assertEqual(protected.status_code, 200, protected.get_json())

        admin_trust = self.client.post(
            "/api/auth/trust-device",
            base_url="https://localhost",
            headers=admin_headers,
            json={"client": "android"},
        )
        self.assertEqual(admin_trust.status_code, 201, admin_trust.get_json())
        self.assertTrue(admin_trust.get_json()["trusted_device_token"])
        trusted_admin_login = self.client.post(
            "/api/login",
            base_url="https://localhost",
            json={
                "contact": self.user["contact"],
                "password": "correct horse battery staple",
                "trusted_device_token": admin_trust.get_json()["trusted_device_token"],
            },
        )
        self.assertEqual(trusted_admin_login.status_code, 200, trusted_admin_login.get_json())
        self.assertTrue(trusted_admin_login.get_json().get("trusted_device"))
        self.assertNotIn("mfa_required", trusted_admin_login.get_json())


    def test_trusted_device_requires_consent_skips_mfa_and_can_be_revoked(self):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })

        first_login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertTrue(first_login.get_json()["mfa_required"])
        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": first_login.get_json()["challenge_token"],
                "code": mfa._totp_at(secret),
                "client": "android",
            },
        )
        self.assertEqual(verified.status_code, 200, verified.get_json())
        self.assertFalse(verified.get_json().get("trusted_device_token"))
        self.assertNotIn("Set-Cookie", verified.headers)
        self.assertEqual(self.user.get("mfa_trusted_devices", []), [])

        session_headers = {"Authorization": "Bearer " + verified.get_json()["access_token"]}
        trust = self.client.post(
            "/api/auth/trust-device",
            headers=session_headers,
            base_url="https://localhost",
            json={"client": "android"},
        )
        self.assertEqual(trust.status_code, 201, trust.get_json())
        token = trust.get_json()["trusted_device_token"]
        self.assertTrue(token)
        stored = self.user["mfa_trusted_devices"]
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["token_hash"], mfa._trusted_device_hash(token))
        self.assertNotEqual(stored[0]["token_hash"], token)

        trusted_login = self.client.post(
            "/api/login",
            base_url="https://localhost",
            json={
                "contact": self.user["contact"],
                "password": "correct horse battery staple",
                "trusted_device_token": token,
            },
        )
        self.assertEqual(trusted_login.status_code, 200, trusted_login.get_json())
        self.assertTrue(trusted_login.get_json()["trusted_device"])
        self.assertNotIn("challenge_token", trusted_login.get_json())

        trusted_headers = {
            "Authorization": "Bearer " + trusted_login.get_json()["access_token"],
            "X-Revela-Trusted-Device": token,
        }
        devices = self.client.get("/api/auth/trusted-devices", headers=trusted_headers, base_url="https://localhost")
        self.assertEqual(devices.status_code, 200, devices.get_json())
        self.assertTrue(devices.get_json()["devices"][0]["current_device"])
        device_id = devices.get_json()["devices"][0]["id"]

        revoked = self.client.delete(
            f"/api/auth/trusted-devices/{device_id}",
            headers=trusted_headers,
            base_url="https://localhost",
        )
        self.assertEqual(revoked.status_code, 200, revoked.get_json())

        after_revoke = self.client.post(
            "/api/login",
            base_url="https://localhost",
            json={
                "contact": self.user["contact"],
                "password": "correct horse battery staple",
                "trusted_device_token": token,
            },
        )
        self.assertEqual(after_revoke.status_code, 200, after_revoke.get_json())
        self.assertTrue(after_revoke.get_json()["mfa_required"])
        self.assertNotIn("access_token", after_revoke.get_json())


    @patch("backend.mfa_routes.send_verification_email")
    def test_email_mfa_code_verifies_new_device_and_trusts_it(self, send_email):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        sent = {}
        send_email.side_effect = lambda recipient, code, purpose: sent.update({
            "recipient": recipient, "code": code, "purpose": purpose
        })
        first = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertEqual(first.status_code, 200, first.get_json())
        challenge = first.get_json()
        self.assertTrue(challenge["mfa_required"])
        self.assertTrue(challenge["email_available"])
        self.assertEqual(sent["recipient"], self.user["contact"])
        self.assertEqual(sent["purpose"], "mfa_login")
        self.assertNotIn("code", challenge)
        self.assertIn("mfa_email_code_hash", self.user)
        self.assertNotEqual(self.user["mfa_email_code_hash"], sent["code"])

        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={
                "challenge_token": challenge["challenge_token"],
                "code": sent["code"],
                "method": "email",
                "client": "android",
            },
        )
        self.assertEqual(verified.status_code, 200, verified.get_json())
        payload = verified.get_json()
        self.assertTrue(payload["mfa_verified"])
        self.assertFalse(payload.get("trusted_device_token"))
        self.assertNotIn("mfa_email_code_hash", self.user)

        session_headers = {"Authorization": "Bearer " + payload["access_token"]}
        trust = self.client.post(
            "/api/auth/trust-device",
            base_url="https://localhost",
            headers=session_headers,
            json={"client": "android"},
        )
        self.assertEqual(trust.status_code, 201, trust.get_json())
        trusted_token = trust.get_json()["trusted_device_token"]

        second = self.client.post(
            "/api/login",
            json={
                "contact": self.user["contact"],
                "password": "correct horse battery staple",
                "trusted_device_token": trusted_token,
            },
        )
        self.assertEqual(second.status_code, 200, second.get_json())
        self.assertTrue(second.get_json().get("trusted_device"))
        self.assertNotIn("mfa_required", second.get_json())

    @patch("backend.mfa_routes.send_verification_email")
    def test_email_mfa_code_expires_and_is_single_use(self, send_email):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        sent = {}
        send_email.side_effect = lambda recipient, code, purpose: sent.update({"code": code})
        login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        ).get_json()
        self.assertTrue(login["email_available"])
        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={"challenge_token": login["challenge_token"], "code": sent["code"], "method": "email"},
        )
        self.assertEqual(verified.status_code, 200, verified.get_json())
        replay = self.client.post(
            "/api/auth/mfa/login-verify",
            json={"challenge_token": login["challenge_token"], "code": sent["code"], "method": "email"},
        )
        self.assertEqual(replay.status_code, 401, replay.get_json())


    @patch("backend.mfa_routes.send_verification_email")
    def test_email_mfa_code_expires_after_five_minutes(self, send_email):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        sent = {}
        send_email.side_effect = lambda recipient, code, purpose: sent.update({"code": code})
        login = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        ).get_json()
        self.assertTrue(login["email_available"])
        self.user["mfa_email_code_expires_at"] = time.time() - 1
        expired = self.client.post(
            "/api/auth/mfa/login-verify",
            json={"challenge_token": login["challenge_token"], "code": sent["code"], "method": "email"},
        )
        self.assertEqual(expired.status_code, 401, expired.get_json())



    def test_expired_trusted_device_falls_back_to_two_factor(self):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        with self.app.test_request_context("/api/auth/trust-device", method="POST", json={"client": "android"}):
            token, _ = mfa.issue_trusted_device(self.user)
        self.user["mfa_trusted_devices"][0]["expires_at"] = "2000-01-01T00:00:00+00:00"

        login = self.client.post(
            "/api/login",
            json={
                "contact": self.user["contact"],
                "password": "correct horse battery staple",
                "trusted_device_token": token,
            },
        )
        self.assertEqual(login.status_code, 200, login.get_json())
        self.assertTrue(login.get_json()["mfa_required"])
        self.assertNotIn("access_token", login.get_json())

    def test_disabling_mfa_revokes_all_trusted_devices_and_sessions(self):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        with self.app.test_request_context("/api/auth/trust-device", method="POST", json={"client": "android"}):
            mfa.issue_trusted_device(self.user)
        session = auth.create_access_token(self.user, mfa_verified=True)
        response = self.client.post(
            "/api/auth/mfa/disable",
            headers={"Authorization": "Bearer " + session},
            json={
                "password": "correct horse battery staple",
                "code": mfa._totp_at(secret),
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertFalse(self.user["mfa_enabled"])
        self.assertEqual(self.user["token_version"], 1)
        self.assertTrue(all(device.get("revoked_at") for device in self.user["mfa_trusted_devices"]))


    def test_browser_trust_uses_secure_cookie_and_remove_all_revokes_every_device(self):
        secret = mfa._new_secret()
        self.user.update({
            "mfa_enabled": True,
            "mfa_secret_enc": mfa._encrypt_secret(secret),
            "mfa_recovery_code_hashes": [],
        })
        challenge = self.client.post(
            "/api/login",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        ).get_json()
        verified = self.client.post(
            "/api/auth/mfa/login-verify",
            json={"challenge_token": challenge["challenge_token"], "code": mfa._totp_at(secret)},
        ).get_json()
        headers = {"Authorization": "Bearer " + verified["access_token"]}
        trust = self.client.post(
            "/api/auth/trust-device",
            base_url="https://localhost",
            headers=headers,
            json={"client": "web"},
        )
        self.assertEqual(trust.status_code, 201, trust.get_json())
        cookie = trust.headers.get("Set-Cookie", "")
        self.assertIn("revela_trusted_device=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("SameSite=None", cookie)
        self.assertIsNone(trust.get_json().get("trusted_device_token"))

        next_login = self.client.post(
            "/api/login",
            base_url="https://localhost",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertTrue(next_login.get_json().get("trusted_device"))
        session_headers = {"Authorization": "Bearer " + next_login.get_json()["access_token"]}
        devices = self.client.get(
            "/api/auth/trusted-devices",
            base_url="https://localhost",
            headers=session_headers,
        )
        self.assertTrue(devices.get_json()["devices"][0]["current_device"])

        removed = self.client.delete(
            "/api/auth/trusted-devices",
            base_url="https://localhost",
            headers=session_headers,
        )
        self.assertEqual(removed.status_code, 200, removed.get_json())
        after_remove = self.client.post(
            "/api/login",
            base_url="https://localhost",
            json={"contact": self.user["contact"], "password": "correct horse battery staple"},
        )
        self.assertTrue(after_remove.get_json()["mfa_required"])


if __name__ == "__main__":
    unittest.main()
