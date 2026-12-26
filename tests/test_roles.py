"""Hardening item 4: Owner, Admin, Member and Viewer, checked by the server on every endpoint, and one company never
reaching another's data, even with the right ID. Item 7d: the audit log."""
from unittest import mock

from fastapi import APIRouter, FastAPI
from sqlalchemy import select

from backend import access, team_api
from backend.agent_db import RiskAssessment, TestDraft, TestRun
from backend.db import AuditEntry, Invitation, JiraBoard, JiraTask, Membership, Project, SessionLocal, User, now
from backend.main import app

from .test_crud import PASSWORD, SPEC, count, row
from .test_gate_three import GateThreeCase

ROUTES = list(access.api_routes(app))


class RoleCase(GateThreeCase):
    """Ada's workspace, with a connected repository, an analysis, a run and a ticket, and people in it."""

    def setUp(self):
        super().setUp()
        team_api.invites_by_user._fails.clear()
        mock.patch.object(team_api, "send_email", lambda to, subject, text: self.mail.append((to, text))).start()

    def tearDown(self):
        with SessionLocal() as db:
            for model in (JiraTask, JiraBoard):
                db.query(model).delete()
            db.commit()
        super().tearDown()

    def add_board(self, set_by: int) -> int:
        """A Jira board with both switches on, approved by this person, and one task. Read a moment ago, so nobody asks Jira."""
        with SessionLocal() as db:
            db.merge(JiraBoard(project_id=self.project_id, methodology="kanban", statuses="[]", initial_status="1", done_status="2",
                               auto_file=True, auto_done=True, set_by=set_by, tried_at=now()))
            db.query(JiraTask).delete()
            task = JiraTask(project_id=self.project_id, key="QA-1", summary="Cart total", kind="Task", status_id="1", status="To Do",
                            category="new")
            db.add(task)
            db.commit()
            return task.id

    def join(self, role: str, by=None):
        """Someone with an account of their own is invited and accepts."""
        email = f"{role}@example.com"
        client = self.new_client()
        self.assertEqual(self.signup(email, name=f"Vera {role}", client=client).status_code, 200)
        res = (by or self.client).post("/api/team/invitations", json={"email": email, "role": role})
        self.assertEqual(res.status_code, 201, res.text)
        invitation, = client.get("/api/team").json()["received"]
        res = client.post(f"/api/team/invitations/{invitation['id']}/accept")
        self.assertEqual((res.status_code, res.json()["role"]), (200, role), res.text)
        return client

    def member_id(self, role):
        return row(User, email=f"{role}@example.com").id

    def ask(self, client, method, path):
        for name in ("assessment_id", "draft_id", "ticket_id", "invitation_id", "user_id", "run_id", "task_id", "name"):
            path = path.replace("{%s}" % name, "999999")
        return client.request(method, path.replace("{answer}", "accept"), json={} if method == "POST" else None)


class PermissionTests(RoleCase):
    def test_every_route_answers_403_below_its_role_and_not_above(self):
        self.assertGreater(len(ROUTES), 35)
        clients = {role: self.join(role) for role in ("viewer", "member", "admin")}
        for role, client in clients.items():
            for method, path, permission in ROUTES:
                if path in ("/api/team/leave", "/api/disconnect", "/api/account/delete") and permission != "connect":
                    continue
                allowed = access.ROLES.index(role) >= access.ROLES.index(access.NEEDS[permission])
                if allowed and path in ("/api/disconnect", "/api/targets", "/api/jira/mcp/connect"):
                    continue  # admin may: covered below, and it would end the test's own project or call Atlassian
                status = self.ask(client, method, path).status_code
                self.assertEqual(status == 403, not allowed, f"{role} {method} {path} ({permission}): {status}")
        for method, path, _ in ROUTES:
            self.assertEqual(self.ask(self.new_client(), method, path).status_code, 401, f"{method} {path}")

    def test_a_route_that_names_no_permission_stops_the_server(self):
        bad = FastAPI()
        bad.get("/api/forgotten")(lambda: {})
        with self.assertRaisesRegex(RuntimeError, "/api/forgotten"):
            access.check_routes(bad)
        included, router = FastAPI(), APIRouter(prefix="/api/hidden")
        router.get("/forgotten")(lambda: {})
        included.include_router(router)  # the way every real route is added
        with self.assertRaisesRegex(RuntimeError, "/api/hidden/forgotten"):
            access.check_routes(included)
        access.check_routes(app)

    def test_an_unknown_role_in_the_database_may_do_nothing(self):
        client = self.join("viewer")
        with SessionLocal() as db:
            db.get(Membership, self.member_id("viewer")).role = "superuser"
            db.commit()
        self.assertEqual(client.get("/api/analysis/pull-requests").status_code, 403)

    def test_people_in_a_workspace_share_its_project(self):
        viewer, member = self.join("viewer"), self.join("member")
        for client in (viewer, member):
            session = client.get("/api/session").json()
            self.assertEqual((session["project"]["repo"], session["workspace"]["id"]), ("ada/shop", self.uid))
            self.assertEqual(len(client.get("/api/analysis/pull-requests").json()["items"]), 1)
        self.assertEqual(self.apply(client=viewer, specs=[{"name": "a.spec.ts", "text": SPEC % "a"}]).status_code, 403)
        self.assertEqual(self.apply(client=member, specs=[{"name": "a.spec.ts", "text": SPEC % "a"}]).status_code, 200)
        self.assertEqual(self.approve(client=viewer).status_code, 403)
        self.assertEqual(self.jira.got, [])
        res = self.approve(client=member)  # filed with the workspace's Jira link: the member has none of their own
        self.assertEqual((res.json()["state"], res.json()["filed_by"]), ("filed", "api_token"), res.text)

    def test_an_admin_connects_the_workspaces_project_not_their_own(self):
        admin = self.join("admin")
        with SessionLocal() as db:
            user, owner = db.get(User, self.member_id("admin")), db.get(User, self.uid)
            user.github_token, user.atlassian_token = owner.github_token, None
            from backend.security import seal
            user.atlassian_token = seal("atl")
            db.commit()
        self.add_board(self.uid)
        self.assertEqual(admin.post("/api/connect", json={"repo": "ada/other", "project_key": "WEB"}).status_code, 200)
        self.assertEqual((count(JiraBoard), count(JiraTask)), (0, 0))  # they were about the Jira project it left
        self.assertEqual(count(Project), 1)
        project = row(Project)
        self.assertEqual((project.user_id, project.connected_by, project.repo), (self.uid, self.member_id("admin"), "ada/other"))
        self.assertEqual(admin.post("/api/disconnect").status_code, 204)
        self.assertEqual(count(Project), 0)


class BoardTests(RoleCase):
    """The Jira board (T-068) in a shared workspace."""

    def test_each_role_is_told_what_it_may_do(self):
        task = self.add_board(self.uid)
        for role, settings, link in (("viewer", False, False), ("member", False, True), ("admin", True, True)):
            client = self.join(role)
            board = client.get("/api/jira").json()
            self.assertEqual(board["can"], {"settings": settings, "link": link, "mcp": False}, role)
            self.assertEqual([t["key"] for t in board["tasks"]], ["QA-1"])
            res = client.post(f"/api/jira/tasks/{task}/link", json={"words": "discount"})
            self.assertEqual(res.status_code, 200 if link else 403, role)
        self.assertEqual(self.client.get("/api/jira").json()["can"], {"settings": True, "link": True, "mcp": True})

    def test_the_automation_stops_when_the_person_who_approved_it_may_no_longer_do_so(self):
        admin = self.join("admin")
        who = self.member_id("admin")
        ways = {"nothing happened": (lambda: None, True),
                "demoted": (lambda: self.client.post(f"/api/team/members/{who}/role", json={"role": "member"}), False),
                "left": (lambda: admin.post("/api/team/leave"), False)}
        for name, (go, still_on) in ways.items():
            self.add_board(who)
            go()
            board = row(JiraBoard)
            self.assertEqual((board.auto_file, board.auto_done), (still_on, still_on), name)
        self.add_board(who)
        self.assertEqual(admin.post("/api/account/delete", json={"password": PASSWORD}).status_code, 204)
        self.assertEqual((row(JiraBoard).auto_file, row(JiraBoard).set_by), (False, None))


class OtherCompanyTests(RoleCase):
    def test_ids_of_another_company_are_404(self):
        with SessionLocal() as db:
            draft = TestDraft(project_id=self.project_id, repo="ada/shop", pr_number=4, area="cart", kind="ui", priority="high",
                              name="x.spec.ts", content=SPEC % "x", source="model", compiled=True)
            db.add(draft)
            db.commit()
            ids = {"assessment_id": db.scalar(select(RiskAssessment.id)), "draft_id": draft.id, "ticket_id": self.ticket.id,
                   "run_id": db.scalar(select(TestRun.run_id)), "user_id": self.uid, "invitation_id": 1,
                   "task_id": self.add_board(self.uid)}
        viewer = self.join("viewer")
        ids["user_id"] = self.member_id("viewer")
        bob = self.new_client()
        self.connected_user("bob@example.com", repo="ada/shop", client=bob)  # even the same repository name
        bodies = {"approve": {}, "reject": {"note": "no"}, "role": {"role": "admin"}, "link": {"words": "cart"}}
        checked = 0
        for method, path, _ in ROUTES:
            if "{" not in path or "{name}" in path or "{answer}" in path:
                continue
            for name, value in ids.items():
                path = path.replace("{%s}" % name, str(value))
            params = {"path": "result.json"} if path.endswith("/evidence") else None
            res = bob.request(method, path, params=params, json=bodies.get(path.split("/")[-1]) if method == "POST" else None)
            self.assertEqual(res.status_code, 404, f"{method} {path}: {res.text}")
            checked += 1
        self.assertGreaterEqual(checked, 11)
        for path in ("/api/analysis/pull-requests", "/api/tickets", "/api/runs?pr_number=4", "/api/drafts?pr_number=4"):
            self.assertEqual(bob.get(path).json()["items"], [], path)
        self.assertEqual(viewer.get(f"/api/tickets/{self.ticket.id}").status_code, 200)  # the same ID, inside the company
        self.assertEqual(row(Membership).role, "viewer")
        self.assertEqual(self.jira.got, [])


class TeamTests(RoleCase):
    def test_only_the_confirmed_address_can_accept(self):
        self.client.post("/api/team/invitations", json={"email": "eve@example.com", "role": "admin"})
        invitation = row(Invitation)
        self.assertIn("eve@example.com", self.mail[-1][0])
        mallory = self.new_client()
        self.signup("mallory@example.com", client=mallory)
        self.assertEqual(mallory.get("/api/team").json()["received"], [])
        self.assertEqual(mallory.post(f"/api/team/invitations/{invitation.id}/accept").status_code, 404)
        self.assertEqual(count(Membership), 0)

    def test_an_admin_cannot_make_admins_or_touch_the_owner(self):
        admin, _ = self.join("admin"), self.join("member")
        self.assertEqual(admin.post("/api/team/invitations", json={"email": "x@example.com", "role": "admin"}).status_code, 403)
        self.assertEqual(admin.post(f"/api/team/members/{self.member_id('member')}/role", json={"role": "admin"}).status_code, 403)
        self.assertEqual(admin.post(f"/api/team/members/{self.member_id('admin')}/role", json={"role": "viewer"}).status_code, 403)
        for path in (f"/api/team/members/{self.uid}", f"/api/team/members/{self.member_id('admin')}"):
            self.assertIn(admin.delete(path).status_code, (403, 404))
        self.assertEqual(admin.post(f"/api/team/members/{self.member_id('member')}/role", json={"role": "viewer"}).status_code, 200)
        self.assertEqual(self.client.post("/api/team/invitations", json={"email": "x@example.com", "role": "owner"}).status_code, 422)

    def test_a_removed_person_loses_access_at_once(self):
        member = self.join("member")
        self.assertEqual(self.client.delete(f"/api/team/members/{self.member_id('member')}").status_code, 204)
        self.assertEqual(member.get("/api/analysis/pull-requests").json()["items"], [])
        self.assertEqual(member.get("/api/team").json()["role"], "owner")  # of their own, empty workspace
        self.assertEqual(member.get(f"/api/tickets/{self.ticket.id}").status_code, 404)

    def test_someone_with_their_own_project_cannot_join_and_strand_it(self):
        bob = self.new_client()
        self.connected_user("bob@example.com", repo="bob/shop", client=bob)
        self.client.post("/api/team/invitations", json={"email": "bob@example.com", "role": "member"})
        invitation, = bob.get("/api/team").json()["received"]
        self.assertEqual(bob.post(f"/api/team/invitations/{invitation['id']}/accept").status_code, 409)
        self.assertEqual(count(Membership), 0)

    def test_joining_withdraws_the_invitations_to_the_workspace_left_behind(self):
        bob = self.new_client()
        self.signup("bob@example.com", client=bob)
        self.assertEqual(bob.post("/api/team/invitations", json={"email": "eve@example.com", "role": "viewer"}).status_code, 201)
        self.client.post("/api/team/invitations", json={"email": "bob@example.com", "role": "member"})
        invitation, = bob.get("/api/team").json()["received"]
        self.assertEqual(bob.post(f"/api/team/invitations/{invitation['id']}/accept").status_code, 200)
        self.assertEqual(count(Invitation), 0)

    def test_the_project_stops_using_the_links_of_someone_who_is_out(self):
        admin, member = self.join("admin"), self.join("member")
        ways_out = {"admin": lambda: self.client.delete(f"/api/team/members/{self.member_id('admin')}"),
                    "member": lambda: member.post("/api/team/leave")}
        for who, go in ways_out.items():
            with SessionLocal() as db:
                db.get(Project, self.project_id).connected_by = self.member_id(who)
                db.commit()
            self.assertEqual(go().status_code, 204, who)
            self.assertIsNone(row(Project).connected_by, who)
        self.assertEqual(admin.get("/api/team").json()["role"], "owner")  # of their own workspace again

    def test_a_member_who_deletes_their_account_leaves_the_project_alone(self):
        member = self.join("member")
        self.assertEqual(member.post("/api/account/delete", json={"password": PASSWORD}).status_code, 204)
        self.assertEqual((count(Project), count(Membership)), (1, 0))
        self.assertEqual(self.client.post("/api/account/delete", json={"password": PASSWORD}).status_code, 204)
        self.assertEqual(count(Project), 0)


class AuditTests(RoleCase):
    def test_who_did_what_is_on_record_and_only_for_admins(self):
        self.approve()
        self.assertEqual(self.new_client().post("/auth/login", json={"email": "ada@example.com", "password": "wrong pass 1"}).status_code, 401)
        viewer, admin = self.join("viewer"), self.join("admin")
        self.assertEqual(viewer.get("/api/team/audit").status_code, 403)
        items = admin.get("/api/team/audit").json()["items"]
        seen = {i["action"] for i in items}
        self.assertLessEqual({"project.connected", "ticket.approved", "login.failed", "team.invited", "team.joined"}, seen)
        self.assertTrue(all(i["ip"] and i["at"] for i in items))
        self.assertEqual({i["who"] for i in items if i["action"] == "ticket.approved"}, {"Ada Lovelace"})
        with SessionLocal() as db:
            text = " ".join(f"{r.action} {r.target}" for r in db.scalars(select(AuditEntry)))
        for secret in (PASSWORD, "wrong pass 1", "gh-token", "atl-token"):
            self.assertNotIn(secret, text)

    def test_pages_of_the_log_do_not_repeat_or_skip(self):
        self.join("viewer")
        seen, before = [], ""
        while True:
            page = self.client.get(f"/api/team/audit?limit=2{before}").json()
            seen += [i["id"] for i in page["items"]]
            if not page["next"]:
                break
            before = f"&before={page['next']}"
        self.assertEqual(seen, sorted(set(seen), reverse=True))
        self.assertEqual(len(seen), count(AuditEntry, workspace_id=self.uid))


del GateThreeCase  # its own tests run in test_gate_three
