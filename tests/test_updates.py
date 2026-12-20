"""About facts, release discovery, signed manifests, verified downloads and the installer hand-over.

Synthetic releases, keys and packages only, in private temporary folders. No test contacts GitHub, PayPal or any
other external service: network answers come from an in-process fake or from a local HTTP server reached through an
injected connection, and ISSigTool is replaced by recorded stand-ins (named "stand-in" below). What these tests
prove about the real ISSigTool is therefore limited to how Pecunia calls it and reads its exit code.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import http.server
import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pecunia import api, app, distribution, notices, profiles, project, releases, session, update_network, updates
from pecunia.releases import ReleaseError

REPOSITORY = "synthetic-owner/pecunia-test"
KEY = {"key-id": "a" * 64, "public-x": "b" * 64, "public-y": "c" * 64}
WAIT = 30


def signature_for(content: bytes) -> bytes:
    return b"stand-in-signature:" + hashlib.sha256(content).hexdigest().encode()


class StandInVerifier:
    """Stand-in for IssigVerifier: accepts exactly the signature computed by signature_for."""

    def __init__(self):
        self.calls = []

    def verify(self, scratch, content, signature, public_key, *, timeout=releases.VERIFIER_TIMEOUT):
        self.calls.append((content, signature, public_key))
        if signature != signature_for(content):
            raise ReleaseError("update.signature_invalid")


class FakeTransport:
    """URL -> bytes or ReleaseError. Records every URL; `gate` can hold the first request open."""

    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.calls = []
        self.gate = None
        self.entered = threading.Event()

    def get(self, url, *, accept, limit, deadline, allowed_redirect_hosts=frozenset(), expected_size=None,
            progress=None, cancelled=lambda: False):
        self.calls.append(url)
        self.entered.set()
        if self.gate is not None:
            while not self.gate.wait(0.01):
                if cancelled():
                    raise ReleaseError("update.cancelled")
        answer = self.answers.get(url)
        if answer is None:
            raise ReleaseError("update.network")
        if isinstance(answer, ReleaseError):
            raise answer
        if len(answer) > limit:
            raise ReleaseError("update.response_invalid")
        if progress is not None:
            progress(len(answer))
        if cancelled():
            raise ReleaseError("update.cancelled")
        return answer


def asset(name, data, tag, digest=True):
    return {"name": name, "size": len(data), "state": "uploaded",
            "browser_download_url": f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}",
            "digest": "sha256:" + hashlib.sha256(data).hexdigest() if digest else None}


class SyntheticRelease:
    """One release with its two packages, a manifest and a stand-in signature."""

    def __init__(self, version="1.2.0", notes="ADD: synthetic feature\nFIX: synthetic defect", *, published_at=None):
        self.version, self.tag = version, "v" + version
        self.portable = b"PK synthetic portable " + version.encode() * 50
        self.installer = b"MZ synthetic installer " + version.encode() * 70
        self.packages = [
            {"distribution": "portable", "file_name": releases.package_name(version, "portable"),
             "size": len(self.portable), "sha256": hashlib.sha256(self.portable).hexdigest()},
            {"distribution": "installed", "file_name": releases.package_name(version, "installed"),
             "size": len(self.installer), "sha256": hashlib.sha256(self.installer).hexdigest()}]
        self.manifest = releases.manifest_bytes(version, self.packages)
        self.signature = signature_for(self.manifest)
        self.notes = notes
        self.published_at = published_at

    def files(self):
        return {releases.MANIFEST_NAME: self.manifest, releases.SIGNATURE_NAME: self.signature,
                self.packages[0]["file_name"]: self.portable, self.packages[1]["file_name"]: self.installer}

    def entry(self, **changes):
        entry = {"tag_name": self.tag, "draft": False, "prerelease": False, "body": self.notes,
                 "published_at": self.published_at,
                 "assets": [asset(name, data, self.tag) for name, data in self.files().items()]}
        entry.update(changes)
        return entry

    def answers(self, *entries):
        result = {f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30":
                  json.dumps(list(entries) or [self.entry()]).encode()}
        for name, data in self.files().items():
            result[f"https://github.com/{REPOSITORY}/releases/download/{self.tag}/{name}"] = data
        return result


def channel(verifier=None):
    return releases.Channel(REPOSITORY, KEY, verifier or StandInVerifier())


class Private(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()


class Versions(unittest.TestCase):
    def test_only_stable_three_part_tags_are_release_versions(self):
        self.assertEqual(releases.stable_tag_version("v1.10.0"), (1, 10, 0))
        for tag in ("1.2.0", "v1.2", "v1.2.0-rc.1", "v01.2.0", "v1.2.0 ", "V1.2.0", "v1.2.0.0", "v1.2.x", None, 120,
                    "v1234567890.0.0", "v1.2.0+build"):
            self.assertIsNone(releases.stable_tag_version(tag), tag)

    def test_versions_compare_by_number_and_a_release_follows_its_own_prerelease(self):
        self.assertTrue(releases.is_newer((1, 10, 0), "1.9.9"))
        self.assertTrue(releases.is_newer((1, 0, 0), "1.0.0-dev"))
        self.assertFalse(releases.is_newer((1, 0, 0), "1.0.0"))
        self.assertFalse(releases.is_newer((0, 9, 9), "1.0.0-dev"))
        self.assertFalse(releases.is_newer((1, 9, 9), "1.10.0"))


class Discovery(Private):
    def discover(self, answers, version="1.0.0", verifier=None):
        transport = FakeTransport(answers)
        return releases.discover(channel(verifier), version, transport, self.scratch), transport

    def test_the_newest_stable_release_is_offered_after_its_manifest_verifies(self):
        old, new = SyntheticRelease("1.1.0"), SyntheticRelease("1.10.0")
        answers = {**old.answers(), **new.answers()}
        draft = SyntheticRelease("9.0.0").entry(draft=True)
        pre = SyntheticRelease("8.0.0").entry(prerelease=True)
        odd = SyntheticRelease("7.0.0").entry(tag_name="latest")
        listing = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"
        answers[listing] = json.dumps([old.entry(published_at="2099-12-31T23:59:59Z"), draft, pre, odd,
                                      new.entry(published_at="2000-01-01T00:00:00Z")]).encode()
        verifier = StandInVerifier()
        offer, transport = self.discover(answers, "1.9.9", verifier)
        self.assertEqual((offer.version, offer.tag), ("1.10.0", "v1.10.0"))
        self.assertEqual(offer.changelog_url, f"https://github.com/{REPOSITORY}/releases/tag/v1.10.0")
        self.assertEqual(offer.packages["portable"].sha256, new.packages[0]["sha256"])
        self.assertEqual(offer.notes, new.notes)
        self.assertEqual(offer.published_at, "2000-01-01T00:00:00Z")
        self.assertEqual(verifier.calls, [(new.manifest, new.signature, KEY)])
        # Only the listing, the manifest and its signature: packages are never fetched by a check.
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(all(url.startswith(("https://api.github.com/", f"https://github.com/{REPOSITORY}/"))
                            for url in transport.calls))

    def test_publication_metadata_is_optional_and_cannot_change_release_verification_or_network_requests(self):
        release = SyntheticRelease()
        listing = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"
        samples = ["2026-11-25T23:30:00Z", "2024-02-29T00:00:00Z", "2099-12-31T23:59:59Z",
                   None, "", "2026-02-30T00:00:00Z", "2026-11-25", "2026-11-25T24:00:00Z",
                   "0000-01-01T00:00:00Z", "2026-11-25T00:00:00", "2026-11-25T00:00:00Z\n",
                   "<script>alert(1)</script>", 123, True, [], {}]
        for index, value in enumerate(samples):
            with self.subTest(published_at=value):
                answers = release.answers(release.entry(published_at=value))
                verifier = StandInVerifier()
                offer, transport = self.discover(answers, verifier=verifier)
                self.assertEqual(offer.published_at, value if index < 3 else None)
                self.assertEqual(offer.version, release.version)
                self.assertEqual(offer.packages["portable"].sha256, release.packages[0]["sha256"])
                self.assertEqual(verifier.calls, [(release.manifest, release.signature, KEY)])
                self.assertEqual(transport.calls, [listing,
                    f"https://github.com/{REPOSITORY}/releases/download/{release.tag}/{releases.MANIFEST_NAME}",
                    f"https://github.com/{REPOSITORY}/releases/download/{release.tag}/{releases.SIGNATURE_NAME}"])
        entry = release.entry()
        del entry["published_at"]
        self.assertIsNone(self.discover(release.answers(entry))[0].published_at)

    def test_signature_verification_uses_only_the_remaining_check_budget_and_late_results_are_refused(self):
        release = SyntheticRelease()
        times = iter((0.0, 1.0, 29.0, 31.0))
        budgets = []
        class Verifier:
            def verify(self, *args, timeout):
                budgets.append(timeout)
        with self.assertRaises(ReleaseError) as caught:
            releases.discover(channel(Verifier()), "1.0.0", FakeTransport(release.answers()), self.scratch,
                              clock=lambda: next(times))
        self.assertEqual(caught.exception.code, "update.timeout")
        self.assertEqual(budgets, [1.0])

    def test_late_current_results_and_late_release_notes_never_become_completed_checks(self):
        for newer in (False, True):
            with self.subTest(newer=newer):
                clock = [0.0]
                release = SyntheticRelease("1.2.0" if newer else "1.0.0")
                original_json = releases._json
                def late_json(raw):
                    result = original_json(raw)
                    clock[0] = 31.0
                    return result
                def late_notes(body):
                    clock[0] = 31.0
                    return "synthetic notes"
                target = "release_notes" if newer else "_json"
                with mock.patch.object(releases, target, side_effect=late_notes if newer else late_json):
                    with self.assertRaises(ReleaseError) as caught:
                        releases.discover(channel(), "1.0.0", FakeTransport(release.answers()), self.scratch,
                                          clock=lambda: clock[0])
                self.assertEqual(caught.exception.code, "update.timeout")

    def test_same_older_or_missing_releases_offer_nothing(self):
        release = SyntheticRelease("1.0.0")
        self.assertIsNone(self.discover(release.answers(), "1.0.0")[0])
        self.assertIsNone(self.discover(release.answers(), "1.0.1")[0])
        listing = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"
        offer, transport = self.discover({listing: b"[]"}, "1.0.0")
        self.assertIsNone(offer)
        self.assertEqual(transport.calls, [listing])
        self.assertEqual(self.discover(release.answers(), "1.0.0-dev")[0].version, "1.0.0")

    def test_a_bad_signature_stops_before_the_manifest_is_used(self):
        release = SyntheticRelease()
        answers = release.answers()
        answers[f"https://github.com/{REPOSITORY}/releases/download/{release.tag}/{releases.SIGNATURE_NAME}"] = \
            signature_for(b"another manifest")
        entry = release.entry()
        entry["assets"] = [asset(name, answers.get(f"https://github.com/{REPOSITORY}/releases/download/{release.tag}/{name}"), release.tag)
                           for name in release.files()]
        answers[f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"] = json.dumps([entry]).encode()
        with self.assertRaises(ReleaseError) as caught:
            self.discover(answers)
        self.assertEqual(caught.exception.code, "update.signature_invalid")

    def test_invalid_listings_and_assets_are_refused(self):
        release = SyntheticRelease()
        listing = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"

        def refused(entries=None, raw=None):
            answers = release.answers()
            answers[listing] = raw if raw is not None else json.dumps(entries).encode()
            with self.assertRaises(ReleaseError) as caught:
                self.discover(answers)
            return caught.exception.code

        self.assertEqual(refused(raw=b'{"not": "a list"}'), "update.response_invalid")
        self.assertEqual(refused(raw=b'[{"draft": false, "draft": true}]'), "update.response_invalid")
        self.assertEqual(refused(raw=b"\xef\xbb\xbf[]"), "update.response_invalid")
        self.assertEqual(refused(raw=b"[NaN]"), "update.response_invalid")
        self.assertEqual(refused([{"tag_name": "v2.0.0", "draft": "no", "prerelease": False}]), "update.response_invalid")
        self.assertEqual(refused([release.entry()] * 31), "update.response_invalid")
        entry = release.entry()
        entry["assets"] = entry["assets"][1:]  # manifest missing
        self.assertEqual(refused([entry]), "update.response_invalid")
        entry = release.entry()
        entry["assets"].append(dict(entry["assets"][0]))  # duplicate asset
        self.assertEqual(refused([entry]), "update.response_invalid")
        entry = release.entry()
        entry["assets"][2]["browser_download_url"] = "https://example.invalid/evil.zip"
        self.assertEqual(refused([entry]), "update.response_invalid")
        entry = release.entry()
        entry["assets"][2]["size"] += 1
        self.assertEqual(refused([entry]), "update.response_invalid")
        entry = release.entry()
        entry["assets"][3]["digest"] = "sha256:" + "0" * 64  # GitHub digest disagrees with the signed manifest
        self.assertEqual(refused([entry]), "update.response_invalid")
        entry = release.entry()
        entry["assets"][3]["state"] = "starter"
        self.assertEqual(refused([entry]), "update.response_invalid")
        # Unrelated extra assets, a source archive or a missing GitHub digest are fine.
        entry = release.entry()
        entry["assets"].append(asset("Pecunia-source.zip", b"zip", release.tag))
        for item in entry["assets"]:
            item["digest"] = None
        answers = release.answers(entry)
        self.assertEqual(self.discover(answers)[0].version, "1.2.0")

    def test_release_notes_are_bounded_plain_text(self):
        text = "ADD: one\r\nFIX: two\x00\x1b[31m\u202eevil\u2066<script>alert(1)</script>" + "x" * 30000
        notes = releases.release_notes(text)
        self.assertTrue(notes.startswith("ADD: one\nFIX: two[31mevil<script>alert(1)</script>"))
        self.assertEqual(len(notes), releases.NOTES_LIMIT)
        self.assertEqual(releases.release_notes(None), "")
        with self.assertRaises(ReleaseError):
            releases.release_notes(["not", "text"])


class Manifest(unittest.TestCase):
    def setUp(self):
        self.release = SyntheticRelease()

    def mutated(self, change):
        data = json.loads(self.release.manifest)
        change(data)
        return json.dumps(data).encode()

    def test_the_canonical_manifest_is_accepted(self):
        packages = releases.parse_manifest(self.release.manifest, "1.2.0")
        self.assertEqual(set(packages), {"portable", "installed"})
        self.assertEqual(packages["installed"]["file_name"], "Pecunia-1.2.0-windows-x64-setup.exe")
        self.assertEqual(packages["portable"]["file_name"], "Pecunia-1.2.0-windows-x64-portable.zip")

    def test_contradictory_or_out_of_contract_manifests_are_refused(self):
        cases = [
            lambda d: d.update(version="1.2.1"),
            lambda d: d.update(platform="linux-x64"),
            lambda d: d.update(format_version=2),
            lambda d: d.update(format_version=True),
            lambda d: d.update(extra=1),
            lambda d: d["packages"].pop(),
            lambda d: d["packages"].append(dict(d["packages"][0])),
            lambda d: d["packages"][1].update(distribution="portable"),
            lambda d: d["packages"][0].update(file_name="Pecunia-1.2.0-windows-x64-setup.exe"),
            lambda d: d["packages"][0].update(file_name="../Pecunia.zip"),
            lambda d: d["packages"][0].update(size=0),
            lambda d: d["packages"][0].update(size=True),
            lambda d: d["packages"][0].update(size=releases.PACKAGE_LIMIT + 1),
            lambda d: d["packages"][0].update(sha256="A" * 64),
            lambda d: d["packages"][0].update(url="https://example.invalid/x"),
        ]
        for index, change in enumerate(cases):
            with self.subTest(index), self.assertRaises(ReleaseError) as caught:
                releases.parse_manifest(self.mutated(change), "1.2.0")
            self.assertEqual(caught.exception.code, "update.manifest_invalid")
        for raw in (b'{"format": 1, "format": 2}', b"\xef\xbb\xbf" + self.release.manifest, b"not json",
                    b" " * (releases.MANIFEST_LIMIT + 1)):
            with self.assertRaises(ReleaseError):
                releases.parse_manifest(raw, "1.2.0")


class Verifier(Private):
    """How the real ISSigTool would be called, with a recorded stand-in for subprocess.run."""

    def tool(self, content=b"stand-in tool bytes"):
        path = self.root / "issigtool" / "ISSigTool.exe"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content)
        return path, hashlib.sha256(content).hexdigest(), len(content)

    def test_only_exit_code_zero_authorises_and_the_call_is_fixed(self):
        path, digest, size = self.tool()
        seen = []

        def run(arguments, **options):
            folder = Path(options["cwd"])
            key = folder / "trusted.ispublickey"
            seen.append((arguments, options, key.read_bytes(), sorted(p.name for p in folder.iterdir())))
            return SimpleNamespace(returncode=returned)

        verifier = releases.IssigVerifier(path, digest, size, run=run)
        for returned, expected in ((0, None), (1, "update.signature_invalid"), (2, "update.signature_invalid"),
                                   (-1, "update.signature_invalid"), (3221225477, "update.signature_invalid")):
            if expected is None:
                verifier.verify(self.scratch, b"{}", b"sig", KEY)
            else:
                with self.assertRaises(ReleaseError) as caught:
                    verifier.verify(self.scratch, b"{}", b"sig", KEY)
                self.assertEqual(caught.exception.code, expected)
        arguments, options, key, names = seen[0]
        self.assertEqual(arguments[0], str(path))
        self.assertTrue(Path(arguments[0]).is_absolute())
        self.assertTrue(arguments[1].startswith("--key-file=") and Path(arguments[1][11:]).is_absolute())
        self.assertEqual(arguments[2:4], ["--quiet", "verify"])
        self.assertEqual(Path(arguments[4]).name, releases.MANIFEST_NAME)
        self.assertIs(options["shell"], False)
        self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0), "no console window")
        self.assertGreater(options["timeout"], 0)
        self.assertLessEqual(options["timeout"], releases.VERIFIER_TIMEOUT)
        self.assertEqual(key, ("format issig-public-key\r\nkey-id " + "a" * 64 + "\r\npublic-x " + "b" * 64 +
                               "\r\npublic-y " + "c" * 64 + "\r\n").encode())
        self.assertEqual(names, [releases.MANIFEST_NAME, releases.SIGNATURE_NAME, "trusted.ispublickey"])
        self.assertEqual(list(self.scratch.iterdir()), [], "work folders are removed")

    def test_a_missing_modified_or_failing_tool_never_authorises(self):
        path, digest, size = self.tool()
        calls = []
        run = lambda arguments, **options: calls.append(arguments) or SimpleNamespace(returncode=0)
        with self.assertRaises(ReleaseError) as caught:
            releases.IssigVerifier(self.root / "missing.exe", digest, size, run=run).verify(self.scratch, b"{}", b"s", KEY)
        self.assertEqual(caught.exception.code, "update.verifier_unavailable")
        path.write_bytes(b"stand-in tool bytEs")  # same size, different bytes
        with self.assertRaises(ReleaseError) as caught:
            releases.IssigVerifier(path, digest, size, run=run).verify(self.scratch, b"{}", b"s", KEY)
        self.assertEqual(caught.exception.code, "update.verifier_unavailable")
        self.assertEqual(calls, [])
        path, digest, size = self.tool()
        for failure in (OSError("cannot start"), subprocess.TimeoutExpired("ISSigTool.exe", 1)):
            def run(arguments, **options):
                raise failure
            with self.assertRaises(ReleaseError) as caught:
                releases.IssigVerifier(path, digest, size, run=run).verify(self.scratch, b"{}", b"s", KEY)
            self.assertEqual(caught.exception.code, "update.timeout" if isinstance(failure, subprocess.TimeoutExpired)
                             else "update.verifier_unavailable")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_the_product_channel_uses_the_confirmed_public_key_and_the_qualified_verifier(self):
        self.assertEqual(releases.ISSIGTOOL_SHA256, "aea490d45665a88c0c832d25647d21c1b87962efedb25668caec05678e0fd7c6")
        self.assertEqual(releases.ISSIGTOOL_SIZE, 919184)
        self.assertEqual(releases.bundled_verifier_path().parent.name, "issigtool")
        self.assertEqual(project.REPOSITORY, "stelligera/pecunia")
        self.assertTrue(project.valid_repository(project.REPOSITORY))
        self.assertTrue(project.valid_public_key(project.UPDATE_PUBLIC_KEY))
        self.assertEqual(project.UPDATE_PUBLIC_KEY["key-id"],
                         "09c28c794c0fb32bf4a9bfe9c4d86f6270c844ea79ec2bad890fcad7164e6aa8")
        with mock.patch.object(update_network.ProcessTransport, "get", side_effect=AssertionError("No real network")):
            configured = updates.product_channel()
        self.assertIsNotNone(configured)
        self.assertEqual(configured.repository, project.REPOSITORY)
        self.assertEqual(configured.public_key, project.UPDATE_PUBLIC_KEY)
        self.assertIsNot(configured.public_key, project.UPDATE_PUBLIC_KEY)
        self.assertIsInstance(configured.verifier, releases.IssigVerifier)
        self.assertEqual(configured.verifier.tool, releases.bundled_verifier_path())
        self.assertEqual(project.donation_url(), "https://paypal.me/flavioragnotti")
        self.assertEqual(project.WEBSITE_URL, "https://stelligera.eu/")

    def test_missing_or_malformed_build_configuration_keeps_the_update_channel_disabled(self):
        with mock.patch.object(update_network.ProcessTransport, "get", side_effect=AssertionError("No real network")):
            for value in (None, {}, {**project.UPDATE_PUBLIC_KEY, "key-id": "invalid"},
                          {**project.UPDATE_PUBLIC_KEY, "private-d": "not accepted"}):
                with self.subTest(public_key=value), mock.patch.object(project, "UPDATE_PUBLIC_KEY", value):
                    self.assertIsNone(updates.product_channel())
            for value in (None, "https://example.invalid/repo", "../repository"):
                with self.subTest(repository=value), mock.patch.object(project, "REPOSITORY", value):
                    self.assertIsNone(updates.product_channel())

    def test_the_eu_flag_is_the_official_file_byte_for_byte(self):
        # licenses/README.md records its source; any optimisation or line-ending conversion changes this digest.
        flag = (Path(__file__).resolve().parent.parent / "web" / "assets" / "eu-flag.svg").read_bytes()
        self.assertEqual(hashlib.sha256(flag).hexdigest(),
                         "1ea120046b056c065cf76d830adbee1107dd9c4ddef06ccd641e4578143198b5")

    def test_the_sidebar_repository_link_names_the_configured_repository(self):
        # index.html is static, so its link is written out; it must name the same repository as the update channel.
        page = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'href="https://github.com/{project.REPOSITORY}"', page)
        self.assertEqual(page.count('href="https://github.com/'), 1)


class LocalServer:
    """A local HTTP server answering scripted (status, headers, body) per path; records the Host header asked."""

    def __init__(self, routes):
        self.routes, self.hosts = routes, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.hosts.append(self.headers["Host"])
                status, headers, body = outer.routes.get(self.path, (404, {}, b""))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def connect(self, host):
        return http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(WAIT)


class Transport(unittest.TestCase):
    def serve(self, routes):
        server = LocalServer(routes)
        self.addCleanup(server.close)
        return server, releases.Transport(server.connect)

    def get(self, transport, url, **options):
        options.setdefault("limit", 1000)
        return transport.get(url, accept="application/octet-stream", deadline=float("inf"), **options)

    def test_one_redirect_to_the_exact_storage_host_is_followed(self):
        target = "https://release-assets.githubusercontent.com/github-production-release-asset/1/x?sig=1"
        server, transport = self.serve({"/o/r/releases/download/v1.0.0/a": (302, {"Location": target}, b""),
                                        "/github-production-release-asset/1/x?sig=1": (200, {}, b"payload")})
        body = self.get(transport, "https://github.com/o/r/releases/download/v1.0.0/a",
                        allowed_redirect_hosts=releases.ASSET_STORAGE_HOSTS, expected_size=7)
        self.assertEqual(body, b"payload")
        self.assertEqual(server.hosts, ["github.com", "release-assets.githubusercontent.com"])

    def test_unsafe_redirects_are_refused_before_contacting_them(self):
        for location in ("https://evil.example/x", "http://release-assets.githubusercontent.com/x",
                         "https://127.0.0.1/x", "https://release-assets.githubusercontent.com:8443/x",
                         "/relative", "https://user@release-assets.githubusercontent.com/x", ""):
            server, transport = self.serve({"/a": (302, {"Location": location}, b"")})
            with self.subTest(location), self.assertRaises(ReleaseError) as caught:
                self.get(transport, "https://github.com/a", allowed_redirect_hosts=releases.ASSET_STORAGE_HOSTS)
            self.assertEqual(caught.exception.code, "update.response_invalid")
            self.assertEqual(server.hosts, ["github.com"])

    def test_redirect_loops_are_bounded(self):
        loop = "https://release-assets.githubusercontent.com/a"
        server, transport = self.serve({"/a": (302, {"Location": loop}, b"")})
        with self.assertRaises(ReleaseError):
            self.get(transport, "https://github.com/a", allowed_redirect_hosts=releases.ASSET_STORAGE_HOSTS)
        self.assertEqual(len(server.hosts), releases.MAX_REDIRECTS + 1)

    def test_status_size_encoding_and_rate_limits_are_checked(self):
        server, transport = self.serve({
            "/big": (200, {}, b"x" * 1001), "/gzip": (200, {"Content-Encoding": "gzip"}, b"x"),
            "/missing": (404, {}, b""), "/limited": (403, {"X-RateLimit-Remaining": "0"}, b""),
            "/forbidden": (403, {}, b""), "/many": (429, {}, b""), "/short": (200, {}, b"abc")})
        for path, code, extra in (("/big", "update.response_invalid", {}), ("/gzip", "update.response_invalid", {}),
                                  ("/missing", "update.response_invalid", {}), ("/limited", "update.rate_limited", {}),
                                  ("/forbidden", "update.response_invalid", {}), ("/many", "update.rate_limited", {}),
                                  ("/short", "update.package_invalid", {"expected_size": 4})):
            with self.subTest(path), self.assertRaises(ReleaseError) as caught:
                self.get(transport, "https://api.github.com" + path, **extra)
            self.assertEqual(caught.exception.code, code)

    def test_an_unreachable_service_or_an_expired_deadline_is_reported_without_claiming_offline(self):
        def refused(host):
            raise ConnectionRefusedError("synthetic")
        with self.assertRaises(ReleaseError) as caught:
            self.get(releases.Transport(refused), "https://api.github.com/x")
        self.assertEqual(caught.exception.code, "update.network")
        server, _ = self.serve({"/slow": (200, {}, b"abc")})
        transport = releases.Transport(server.connect, clock=lambda: 10.0)
        with self.assertRaises(ReleaseError) as caught:
            transport.get("https://api.github.com/slow", accept="x", limit=10, deadline=5.0)
        self.assertEqual(caught.exception.code, "update.timeout")

    def test_a_response_finishing_after_the_deadline_is_refused(self):
        clock = [0.0]

        class Response:
            def read(self, size):
                clock[0] = 31.0
                return b""

        transport = releases.Transport(clock=lambda: clock[0])
        with self.assertRaises(ReleaseError) as caught:
            transport._read(Response(), 10, 30.0, None, lambda: False)
        self.assertEqual(caught.exception.code, "update.timeout")

    def test_only_absolute_https_urls_are_requested(self):
        transport = releases.Transport(lambda host: self.fail("no connection"))
        for url in ("http://api.github.com/x", "https://api.github.com:444/x", "https://API.github.com/x",
                    "https://api.github.com/x#f", "https://api.github.com/a b", "file:///etc/passwd", None):
            with self.subTest(url), self.assertRaises(ReleaseError):
                self.get(transport, url)


class FakeManager:
    def __init__(self, enabled=True):
        self.enabled, self.claimed = enabled, []

    def claim_automatic_update_check(self, today):
        if not self.enabled or today in self.claimed:
            return False
        self.claimed.append(today)
        return True


class Service(Private):
    def service(self, answers=None, *, kind=distribution.PORTABLE, configured=True, manager=None,
                scope=distribution.CURRENT_USER,
                launched=None, synchronous=True, today=date(2026, 12, 8)):
        self.transport = FakeTransport(answers)
        self.stop = threading.Event()
        self.launched = launched if launched is not None else []

        def launch(arguments, **options):
            self.launched.append((arguments, options))
            return SimpleNamespace(pid=1)

        return updates.UpdateService(manager or FakeManager(), self.root, self.stop,
                                     channel=channel() if configured else None, kind=kind,
                                     transport=self.transport, today=lambda: today, running_version="1.0.0",
                                     installation_scope=lambda: scope, launch=launch,
                                     start_thread=(lambda target: target()) if synchronous else None)

    def test_an_unconfigured_build_never_contacts_the_network(self):
        service = self.service(configured=False)
        self.assertEqual(service.check(True)["performed"], False)
        result = service.check(False)
        self.assertEqual(result["check"], {"status": "not_configured", "error_code": "update.not_configured"})
        self.assertNotIn("releases_url", result)
        self.assertEqual(self.transport.calls, [])

    def test_automatic_checks_need_consent_and_run_at_most_once_a_day(self):
        release = SyntheticRelease()
        off = self.service(release.answers(), manager=FakeManager(enabled=False))
        self.assertFalse(off.check(True)["performed"])
        self.assertEqual(self.transport.calls, [])
        manager = FakeManager()
        service = self.service(release.answers(), manager=manager)
        self.assertTrue(service.check(True)["performed"])
        calls = len(self.transport.calls)
        self.assertFalse(service.check(True)["performed"])
        self.assertEqual(len(self.transport.calls), calls)
        # A manual check is always possible.
        self.assertTrue(service.check(False)["performed"])
        self.assertGreater(len(self.transport.calls), calls)

    def test_concurrent_checks_return_pending_without_waiting_or_another_transfer(self):
        release = SyntheticRelease()
        service = self.service(release.answers())
        self.transport.gate = threading.Event()
        results = []
        owner = threading.Thread(target=lambda: results.append(service.check(False)))
        owner.start()
        try:
            self.assertTrue(self.transport.entered.wait(WAIT))
            for _ in range(6):
                start = time.monotonic()
                pending = service.check(False)
                self.assertLess(time.monotonic() - start, 2.0)
                self.assertTrue(pending["checking"])
                self.assertFalse(pending["performed"])
            self.assertEqual(len(self.transport.calls), 1)
        finally:
            self.transport.gate.set()
            owner.join(WAIT)
        self.assertFalse(owner.is_alive())
        self.assertEqual(results[0]["check"]["status"], "available")

    def test_failures_and_no_update_are_distinct_states(self):
        service = self.service({})
        self.assertEqual(service.check(False)["check"], {"status": "failed", "error_code": "update.network"})
        release = SyntheticRelease("1.0.0")
        service = self.service(release.answers())
        result = service.check(False)
        self.assertEqual(result["check"], {"status": "current", "error_code": None})
        self.assertEqual(result["releases_url"], f"https://github.com/{REPOSITORY}/releases")

    def test_publication_metadata_reaches_the_status_without_extra_requests(self):
        for value in ("2026-11-25T23:30:00Z", "2026-02-30T00:00:00Z", None):
            with self.subTest(published_at=value):
                release = SyntheticRelease(published_at=value)
                service = self.service(release.answers())
                check = service.check(False)["check"]
                self.assertEqual(check["published_at"], value if value == "2026-11-25T23:30:00Z" else None)
                self.assertEqual(check["status"], "available")
                self.assertEqual(service.status()["check"], check)
                self.assertEqual(len(self.transport.calls), 3)

    def test_a_portable_copy_downloads_only_the_verified_zip_and_delivers_it(self):
        release = SyntheticRelease(published_at="2026-11-25T23:30:00Z")
        service = self.service(release.answers())
        check = service.check(False)["check"]
        self.assertEqual((check["status"], check["version"]), ("available", "1.2.0"))
        self.assertEqual(check["published_at"], release.published_at)
        with self.assertRaises(ReleaseError) as caught:
            service.start_download("0" * 32)
        self.assertEqual(caught.exception.code, "update.offer_unavailable")
        with self.assertRaises(ReleaseError):
            service.verified_portable(check["offer_id"])
        status = service.start_download(check["offer_id"])
        self.assertEqual(status["download"]["state"], "verified")
        self.assertEqual(self.transport.calls[-1].rsplit("/", 1)[1], "Pecunia-1.2.0-windows-x64-portable.zip")
        data, name = service.verified_portable(check["offer_id"])
        self.assertEqual((data, name), (release.portable, "Pecunia-1.2.0-windows-x64-portable.zip"))
        # A repeated click joins the verified download instead of starting another one.
        calls = len(self.transport.calls)
        service.start_download(check["offer_id"])
        self.assertEqual(len(self.transport.calls), calls)
        # Nothing is written to disk and nothing is started for a portable copy.
        self.assertFalse((self.root / "updates").exists() and any((self.root / "updates").iterdir()))
        self.assertEqual(self.launched, [])
        with self.assertRaises(ReleaseError):
            service.prepare_installation(check["offer_id"], lambda: True)

    def test_an_altered_or_truncated_package_is_never_offered(self):
        for tamper in (lambda data: data[:-1], lambda data: data[:-1] + b"!"):
            release = SyntheticRelease()
            answers = release.answers()
            url = f"https://github.com/{REPOSITORY}/releases/download/{release.tag}/{release.packages[0]['file_name']}"
            answers[url] = tamper(answers[url])
            service = self.service(answers)
            offer = service.check(False)["check"]["offer_id"]
            status = service.start_download(offer)
            self.assertEqual((status["download"]["state"], status["download"]["error_code"]),
                             ("failed", "update.package_invalid"))
            with self.assertRaises(ReleaseError):
                service.verified_portable(offer)

    def test_a_download_can_be_cancelled_and_leaves_nothing(self):
        release = SyntheticRelease()
        service = self.service(release.answers(), synchronous=False)
        offer = service.check(False)["check"]["offer_id"]
        self.transport.gate = threading.Event()
        status = service.start_download(offer)
        self.assertEqual(status["download"]["state"], "downloading")
        cancelled = service.cancel_download(offer)
        self.transport.gate.set()
        self.assertEqual(cancelled["download"]["state"], "cancelled")
        self.assertTrue(service._download["done"].is_set(), "cancellation collected the job")
        self.assertEqual(service.status()["download"]["state"], "cancelled")
        with self.assertRaises(ReleaseError):
            service.verified_portable(offer)

    def test_restart_is_refused_until_the_cancelled_job_has_actually_finished(self):
        release = SyntheticRelease()
        service = self.service(release.answers(), synchronous=False)
        offer = service.check(False)["check"]["offer_id"]
        entered, release_read = threading.Event(), threading.Event()
        original_get = self.transport.get
        def held(*args, **kwargs):
            entered.set()
            self.assertTrue(release_read.wait(WAIT))
            return original_get(*args, **kwargs)
        self.transport.get = held
        service.start_download(offer)
        self.assertTrue(entered.wait(WAIT))
        results = []
        cancel = threading.Thread(target=lambda: results.append(service.cancel_download(offer)))
        cancel.start()
        try:
            self.assertTrue(service._download["cancel"].wait(WAIT))
            with self.assertRaises(ReleaseError) as caught:
                service.start_download(offer)
            self.assertEqual(caught.exception.code, "update.busy")
        finally:
            release_read.set()
            cancel.join(WAIT)
        self.assertEqual(results[0]["download"]["state"], "cancelled")

    def test_development_and_unknown_copies_never_download(self):
        release = SyntheticRelease()
        for kind in (distribution.DEVELOPMENT, distribution.UNKNOWN):
            service = self.service(release.answers(), kind=kind)
            offer = service.check(False)["check"]["offer_id"]
            with self.assertRaises(ReleaseError) as caught:
                service.start_download(offer)
            self.assertEqual(caught.exception.code, "update.distribution_unsupported")

    def test_an_installation_for_all_users_is_never_handed_to_an_installer(self):
        release = SyntheticRelease()
        service = self.service(release.answers(), kind=distribution.INSTALLED, scope=distribution.ALL_USERS)
        status = service.check(False)
        self.assertEqual(status["installation"], distribution.ALL_USERS)
        offer = status["check"]["offer_id"]
        with self.assertRaises(ReleaseError) as caught:
            service.start_download(offer)
        self.assertEqual(caught.exception.code, "update.installation_shared")
        self.assertIsNone(service.status()["download"], "nothing is downloaded")
        # Even with a download already verified (scope changed underneath), consent is refused before any file.
        scope = [distribution.CURRENT_USER]
        service = self.service(release.answers(), kind=distribution.INSTALLED)
        service._installation_scope = lambda: scope[0]
        offer = service.check(False)["check"]["offer_id"]
        service.start_download(offer)
        scope[0] = distribution.ALL_USERS
        with self.assertRaises(ReleaseError) as caught:
            service.prepare_installation(offer, lambda: True)
        self.assertEqual(caught.exception.code, "update.installation_shared")
        self.assertIsNone(service.handoff())
        self.assertFalse((self.root / "updates").exists() and any((self.root / "updates").iterdir()))
        self.assertEqual(self.launched, [])

    def test_an_installed_copy_hands_over_only_a_verified_installer_after_consent(self):
        release = SyntheticRelease(published_at="invalid publication metadata")
        service = self.service(release.answers(), kind=distribution.INSTALLED, scope=None)
        offer = service.check(False)["check"]["offer_id"]
        self.assertIsNone(service.status()["installation"])
        with self.assertRaises(ReleaseError) as caught:
            service.start_download(offer)
        self.assertEqual(caught.exception.code, "update.installation_unverified")
        service = self.service(release.answers(), kind=distribution.INSTALLED)
        offer = service.check(False)["check"]["offer_id"]
        self.assertIsNone(service.status()["check"]["published_at"])
        service.start_download(offer)
        with self.assertRaises(ReleaseError) as caught:
            service.prepare_installation(offer, lambda: False)
        self.assertEqual(caught.exception.code, "update.busy")
        self.assertIsNone(service.handoff())
        self.assertFalse(service.launch_installer())
        service.prepare_installation(offer, lambda: True)
        path, package = service.handoff()
        self.assertEqual(path.read_bytes(), release.installer)
        self.assertEqual(path.name, "Pecunia-1.2.0-windows-x64-setup.exe")
        self.assertRegex(path.parent.name, r"install-[0-9a-f]{32}")
        self.assertEqual(path.parent.parent, self.root / "updates")
        # One hand-over only: a replayed request is refused.
        with self.assertRaises(ReleaseError):
            service.prepare_installation(offer, lambda: True)
        self.assertEqual(self.launched, [])
        self.assertTrue(service.launch_installer())
        arguments, options = self.launched[0]
        self.assertEqual(arguments, [str(path), "/CURRENTUSER", "/NORESTART"])
        self.assertIs(options["shell"], False)

    def test_an_installer_replaced_after_verification_is_not_started(self):
        release = SyntheticRelease()
        service = self.service(release.answers(), kind=distribution.INSTALLED)
        offer = service.check(False)["check"]["offer_id"]
        service.start_download(offer)
        service.prepare_installation(offer, lambda: True)
        path, _ = service.handoff()
        path.write_bytes(release.installer[:-1] + b"!")
        with self.assertRaises(ReleaseError) as caught:
            service.launch_installer()
        self.assertEqual(caught.exception.code, "update.package_invalid")
        self.assertEqual(self.launched, [])

    def test_a_failed_launch_is_reported(self):
        release = SyntheticRelease()
        service = self.service(release.answers(), kind=distribution.INSTALLED)
        offer = service.check(False)["check"]["offer_id"]
        service.start_download(offer)
        service.prepare_installation(offer, lambda: True)

        def failing(arguments, **options):
            raise OSError(740, "The requested operation requires elevation")
        service._launch = failing
        with self.assertRaises(ReleaseError) as caught:
            service.launch_installer()
        self.assertEqual(caught.exception.code, "update.launch_failed")

    def test_only_own_finished_work_folders_are_removed(self):
        service = self.service()
        folder = self.root / "updates"
        folder.mkdir()
        own = folder / ("install-" + "1" * 32)
        own.mkdir()
        (own / "Pecunia-1.2.0-windows-x64-setup.exe").write_bytes(b"x")
        foreign = folder / "keep-me"
        foreign.mkdir()
        (foreign / "file").write_bytes(b"x")
        nested = folder / ("verify-" + "2" * 32)
        (nested / "sub").mkdir(parents=True)
        user_file = folder / "notes.txt"
        user_file.write_bytes(b"user")
        self.assertEqual(service.remove_residues(), 1)
        self.assertFalse(own.exists())
        self.assertTrue(foreign.exists() and nested.exists() and user_file.exists())

    def test_a_stopping_instance_refuses_update_actions(self):
        service = self.service(SyntheticRelease().answers())
        offer = service.check(False)["check"]["offer_id"]
        self.stop.set()
        for action in (lambda: service.check(False), lambda: service.start_download(offer)):
            with self.assertRaises(ReleaseError) as caught:
                action()
            self.assertEqual(caught.exception.code, "update.stopping")


class Distribution(Private):
    def label(self, content):
        (self.root / distribution.METADATA_FILE).write_bytes(content)
        return distribution.detect(self.root, frozen=True)

    def test_source_runs_are_development_and_packaged_copies_need_a_valid_label(self):
        self.assertEqual(distribution.detect(self.root, frozen=False), distribution.DEVELOPMENT)
        self.assertEqual(distribution.detect(self.root, frozen=True), distribution.UNKNOWN)
        for kind in (distribution.PORTABLE, distribution.INSTALLED):
            self.assertEqual(self.label(distribution.metadata_bytes(kind)), kind)
        valid = json.loads(distribution.metadata_bytes("portable"))
        for change in ({"distribution": "development"}, {"distribution": "PORTABLE"}, {"platform": "linux-x64"},
                       {"format_version": 2}, {"format": "other"}, {"extra": True}):
            self.assertEqual(self.label(json.dumps({**valid, **change}).encode()), distribution.UNKNOWN, change)
        self.assertEqual(self.label(b'{"distribution":"portable","distribution":"installed"}'), distribution.UNKNOWN)
        self.assertEqual(self.label(b" " * 1025), distribution.UNKNOWN)
        self.assertEqual(self.label(b"\xff"), distribution.UNKNOWN)
        with self.assertRaises(ValueError):
            distribution.metadata_bytes("development")

    def test_an_installed_label_must_match_exactly_one_recorded_installation(self):
        files = self.root / "Program Files"
        shared = files / "Pecunia"
        own = self.root / "Users" / "synthetic" / "Programs" / "Pecunia"
        other = self.root / "Elsewhere"
        for folder in (shared, own, other):
            folder.mkdir(parents=True)

        def scope(folder, user=None, machine=None, program_files=files):
            return distribution.installation_scope(
                folder, read_install_locations=lambda: {distribution.CURRENT_USER: user, distribution.ALL_USERS: machine},
                program_files=lambda: str(program_files))
        self.assertEqual(scope(own, user=str(own) + "\\"), distribution.CURRENT_USER)
        self.assertEqual(scope(shared, machine=str(shared)), distribution.ALL_USERS)
        # Two legitimate installations in different folders are told apart by the folder.
        self.assertEqual(scope(own, user=str(own), machine=str(shared)), distribution.CURRENT_USER)
        self.assertEqual(scope(shared, user=str(own), machine=str(shared)), distribution.ALL_USERS)
        # Fail closed: both entries name this folder, neither does, or an all-users folder outside Program Files.
        self.assertIsNone(scope(own, user=str(own), machine=str(own)))
        self.assertIsNone(scope(own, user=str(other)))
        self.assertIsNone(scope(own))
        self.assertIsNone(scope(other, machine=str(other)))
        self.assertIsNone(scope(files, machine=str(files)), "Program Files itself is not an installation folder")
        for invalid in ("", 7, "x" * 1025, str(self.root / "missing")):
            with self.subTest(invalid=invalid):
                self.assertIsNone(scope(own, user=invalid))

        def unreadable():
            raise OSError("registry")
        self.assertIsNone(distribution.installation_scope(own, read_install_locations=unreadable))
        self.assertIsNone(distribution.installation_scope(None, read_install_locations=lambda: {}))

    def test_the_real_registry_and_program_files_are_read_without_writing(self):
        locations = distribution._read_install_locations()
        self.assertEqual(set(locations), {distribution.CURRENT_USER, distribution.ALL_USERS})
        self.assertTrue(Path(distribution._program_files_folder()).is_dir())


def open_mutex(name, access=0x00100000):
    """(exists, Windows error) for one named mutex, opened with `access` (SYNCHRONIZE by default)."""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenMutexW(access, False, name)
    error = 0 if handle else ctypes.get_last_error()  # the last error is meaningful only after a failure
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle), error


def program_mutex_exists():
    """Whether a copy of Pecunia holds the mutexes that the installer's AppMutex directive checks."""
    local, global_ = (open_mutex(name)[0] for name in
                      (distribution.PROGRAM_MUTEX, distribution.GLOBAL_PREFIX + distribution.PROGRAM_MUTEX))
    assert local == global_, "the session and global mutexes live and die together"
    return local


@contextlib.contextmanager
def setup_running(name):
    """Stand-in for our Setup or Uninstall: hold the named setup mutex like Inno Setup's SetupMutex does."""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateMutexW(None, False, name)
    assert handle
    try:
        yield
    finally:
        kernel32.CloseHandle(handle)


class ProgramMutex(unittest.TestCase):
    def test_the_mutexes_exist_only_while_a_copy_holds_them(self):
        self.assertFalse(program_mutex_exists())
        with distribution.program_mutex():
            self.assertTrue(program_mutex_exists())
            with distribution.program_mutex():  # a second copy
                self.assertTrue(program_mutex_exists())
            self.assertTrue(program_mutex_exists())
        self.assertFalse(program_mutex_exists())

    def test_the_mutexes_grant_existence_checks_only(self):
        with distribution.program_mutex():
            for name in (distribution.PROGRAM_MUTEX, distribution.GLOBAL_PREFIX + distribution.PROGRAM_MUTEX):
                with self.subTest(name=name):
                    self.assertEqual(open_mutex(name), (True, 0))
                    self.assertEqual(open_mutex(name, 0x001F0001), (False, 5), "no MUTEX_ALL_ACCESS for anyone")
                    self.assertEqual(open_mutex(name, 0x0001), (False, 5), "no MUTEX_MODIFY_STATE")

    def test_a_running_setup_is_seen_in_either_namespace(self):
        self.assertFalse(distribution.installer_running())
        for name in (distribution.SETUP_MUTEX, distribution.GLOBAL_PREFIX + distribution.SETUP_MUTEX):
            with self.subTest(name=name), setup_running(name):
                self.assertTrue(distribution.installer_running())
        self.assertFalse(distribution.installer_running())

    def test_pecunia_does_not_start_while_setup_runs_and_touches_no_data(self):
        with tempfile.TemporaryDirectory(prefix="pecunia-setup-running-") as directory:
            data = Path(directory) / "data"
            with setup_running(distribution.SETUP_MUTEX), mock.patch("sys.stderr") as stderr:
                browser = mock.Mock()
                self.assertEqual(app.main(["--data-dir", str(data)], browser_open=browser), 1)
                browser.assert_not_called()
            self.assertFalse(data.exists(), "the data folder is not even created")
            self.assertIn("setup.running:", "".join(call.args[0] for call in stderr.write.call_args_list))
            self.assertFalse(program_mutex_exists())

    def test_the_mutex_names_are_usable_in_inno_setup_directives(self):
        for name in (distribution.PROGRAM_MUTEX, distribution.SETUP_MUTEX):
            self.assertNotRegex(name, r"[{}\\,]")
        script = (Path(__file__).resolve().parent.parent / "scripts" / "pecunia.iss").read_text(encoding="utf-8")
        both = lambda name: name + "," + distribution.GLOBAL_PREFIX + name + "\n"
        self.assertIn("AppMutex=" + both(distribution.PROGRAM_MUTEX), script)
        self.assertIn("SetupMutexName = '" + distribution.SETUP_MUTEX + "';", script)
        self.assertIn("ProgramMutexes = '" + both(distribution.PROGRAM_MUTEX).strip() + "';", script)
        self.assertIn("AppId={{" + distribution.INNO_APP_ID[1:] + "\n", script)
        self.assertIn("UninstallKey = '" + distribution.UNINSTALL_KEY + "';", script)
        for directive in ("CloseApplications=no", "RestartApplications=no", "PrivilegesRequired=lowest",
                          "PrivilegesRequiredOverridesAllowed=dialog", "UsePreviousPrivileges=yes",
                          "ArchitecturesInstallIn64BitMode=x64compatible"):
            self.assertIn(directive + "\n", script)


class WindowsIcon(unittest.TestCase):
    def test_the_owner_icon_is_the_single_source_for_program_setup_and_uninstall(self):
        root = Path(__file__).resolve().parent.parent
        icon = (root / "web" / "assets" / "pecunia.ico").read_bytes()
        self.assertEqual(icon[:4], b"\x00\x00\x01\x00", "an ICO file")
        spec = (root / "scripts" / "pecunia.spec").read_text(encoding="utf-8")
        script = (root / "scripts" / "pecunia.iss").read_text(encoding="utf-8")
        self.assertIn('icon = root / "web" / "assets" / "pecunia.ico"', spec)
        self.assertIn("console=False", spec)
        self.assertIn("SetupIconFile=..\\web\\assets\\pecunia.ico\n", script)
        self.assertIn("UninstallDisplayIcon={app}\\Pecunia.exe\n", script)
        self.assertNotRegex(script, r"IconFilename:", "shortcuts take the icon of Pecunia.exe")


def package_script():
    """scripts/package.py loaded as a module; it is a script, not part of the pecunia package."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "package.py"
    spec = importlib.util.spec_from_file_location("pecunia_package_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NativeInventory(unittest.TestCase):
    """Packaging refuses a bundle whose native files are not exactly the qualified ones."""

    def setUp(self):
        self.package = package_script()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bundle = Path(folder.name)
        for name in self.package.NATIVE_FILES:
            self.write(name, b"MZ synthetic " + name.encode())
        self.write("_internal/base_library.zip", b"PK\x03\x04 synthetic")
        # Synthetic stand-ins cannot have the recorded bytes: the pins become their own digests.
        pins = {name: hashlib.sha256(b"MZ synthetic " + name.encode()).hexdigest()
                for name in self.package.pinned_digests()}
        patcher = mock.patch.object(self.package, "pinned_digests", return_value=pins)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, name, data):
        path = self.bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def check(self):
        self.package.check_native_files(self.bundle, self.package.bundle_files(self.bundle))

    def test_the_qualified_inventory_is_accepted(self):
        self.check()

    def test_an_extra_library_is_refused_whatever_its_name(self):
        for name in ("_internal/ucrtbase.dll", "_internal/api-ms-win-crt-runtime-l1-1-0.dll", "_internal/runtime.bin"):
            with self.subTest(name=name):
                self.write(name, b"MZ foreign runtime")
                with self.assertRaisesRegex(SystemExit, "Unexpected: " + name.replace(".", r"\.")):
                    self.check()
                (self.bundle / name).unlink()

    def test_a_missing_native_file_is_refused(self):
        (self.bundle / "_internal" / "libffi-8.dll").unlink()
        with self.assertRaisesRegex(SystemExit, r"Unexpected: none\. Missing: _internal/libffi-8\.dll"):
            self.check()

    def test_a_pinned_file_with_other_bytes_is_refused(self):
        self.write("_internal/python314.dll", b"MZ other bytes")
        with self.assertRaisesRegex(SystemExit, "recorded SHA-256: _internal/python314.dll"):
            self.check()

    def test_every_recorded_digest_names_a_qualified_native_file(self):
        pins = package_script().pinned_digests()  # a fresh copy of the script, without the synthetic pins
        self.assertLessEqual(set(pins), self.package.NATIVE_FILES)
        for name, sha256 in pins.items():
            self.assertRegex(sha256, r"^[0-9a-f]{64}$", name)

    def test_the_build_searches_only_the_windows_folders_for_libraries(self):
        spec = (Path(__file__).resolve().parent.parent / "scripts" / "pecunia.spec").read_text(encoding="utf-8")
        reduce = spec.index('os.environ["PATH"] = os.pathsep.join([windows_folder(kernel32.GetSystemDirectoryW),')
        self.assertLess(reduce, spec.index("analysis = Analysis("))


def pascal_routine(script: str, header: str) -> str:
    """The text of one Pascal routine of an Inno Setup script, from its header line to its closing 'end;'."""
    start = script.index(header + "\n")
    return script[start:script.index("\nend;\n", start) + len("\nend;\n")]


class UninstallDataChoice(unittest.TestCase):
    """The installer's data choice: its behaviour is exercised outside the repository (docs/TESTING.md); these
    checks keep the order of events and the form of the consent from drifting."""

    root = Path(__file__).resolve().parent.parent
    script = (root / "scripts" / "pecunia.iss").read_text(encoding="utf-8")
    data_script = (root / "scripts" / "pecunia-data.iss").read_text(encoding="utf-8")

    def test_the_choice_is_asked_before_anything_is_removed_and_honoured_only_afterwards(self):
        steps = pascal_routine(self.script, "procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);")
        # A silent uninstall neither asks nor deletes; Inno Setup confirms natively before usAppMutexCheck.
        self.assertLess(steps.index("if UninstallSilent then\n    Exit;"), steps.index("case CurUninstallStep of"))
        self.assertIn("usAppMutexCheck: AskDataChoice;", steps)
        self.assertIn("usPostUninstall: FinishDataChoice;", steps)
        ask = pascal_routine(self.script, "procedure AskDataChoice;")
        self.assertIn("DataRemovalRequested := False;", ask)
        self.assertIn("if not AskDataRemoval(OwnDataFolder, DataRemovalRequested) then\n    Abort;", ask)
        self.assertNotIn("RemoveDataFolder", ask)
        finish = pascal_routine(self.script, "procedure FinishDataChoice;")
        order = [finish.index(text) for text in (
            "if IsAdminInstallMode or IsAdmin then", "if not OwnDataFolderConfirmed then",
            "if not DataRemovalRequested then", "if FileExists(ExpandConstant('{app}\\Pecunia.exe')) then",
            "case RemoveDataFolder(OwnDataFolder, ProgramMutexes) of")]
        self.assertEqual(order, sorted(order), "every check comes before the single removal")
        self.assertEqual(self.script.count("RemoveDataFolder("), 1)

    def test_one_unticked_box_cancel_by_default_and_no_extra_confirmation_or_success_message(self):
        header = "function CreateDataChoiceForm(const Folder: String; var Choice: TNewCheckBox): TSetupForm;"
        form = pascal_routine(self.data_script, header)
        for line in ("Choice.Checked := False;", "UninstallButton.ModalResult := mrOk;",
                     "CancelButton.ModalResult := mrCancel;", "CancelButton.Cancel := True;",
                     "CancelButton.Default := True;", "Result.ActiveControl := Choice;"):
            self.assertIn(line, form)
        self.assertNotIn("UninstallButton.Default", form)
        ask = pascal_routine(self.data_script,
                             "function AskDataRemoval(const Folder: String; var DeleteData: Boolean): Boolean;")
        self.assertIn("DeleteData := Result and Choice.Checked;", ask)
        finish = pascal_routine(self.script, "procedure FinishDataChoice;")
        self.assertNotIn("MB_YESNO", finish)
        self.assertNotIn("DataRemoved:", finish, "a successful removal adds no message")
        for gone in ("DataConfirm", "DataRemoved=", "DataTitle"):
            self.assertNotIn(gone, self.script)

    def test_every_installer_message_exists_in_english_and_italian(self):
        keys = {language: {line.split("=", 1)[0].split(".", 1)[1] for line in self.script.splitlines()
                           if line.startswith(language + ".")} for language in ("english", "italian")}
        self.assertEqual(keys["english"], keys["italian"])
        self.assertTrue({"DataIntro", "DataChoice", "DataWarning", "DataUninstall"} <= keys["english"])


class Notices(unittest.TestCase):
    def test_licence_documents_are_read_from_the_fixed_list_only(self):
        documents = notices.documents()
        identifiers = [document["id"] for document in documents]
        self.assertEqual(identifiers[0], "pecunia")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", documents[0]["text"])
        self.assertTrue(set(identifiers) <= {item[0] for item in notices.DOCUMENTS})
        for required in ("python", "sqlcipher", "openssl", "openpyxl", "defusedxml", "xlsxwriter", "inter",
                         "literata", "remix-icon"):
            self.assertIn(required, identifiers)
        self.assertTrue(all(document["text"] for document in documents))


class Preferences(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "private"
        self.open()

    def open(self):
        self.lock = profiles.acquire_instance_lock(self.data)
        self.manager = session.SessionManager(self.lock)

    def restart(self):
        self.manager.shutdown()
        self.lock.release()
        self.open()

    def tearDown(self):
        self.manager.shutdown()
        self.lock.release()

    def test_automatic_checks_are_off_by_default_and_saved_independently_of_profiles(self):
        self.assertFalse(self.manager.update_check_preference())
        self.assertFalse(self.manager.claim_automatic_update_check("2026-12-08"))
        self.manager.save_public_preferences("dark", "system")
        path = self.data / session.PREFERENCES_FILE
        # Never enabled: the file keeps exactly its earlier content.
        self.assertEqual(path.read_bytes(),
                         b'{"format":"pecunia-preferences","format_version":1,"theme":"dark","language":"system"}')
        self.assertEqual(self.manager.save_update_preference(True), {"update_check_automatic": True})
        self.restart()
        self.assertTrue(self.manager.update_check_preference())
        self.assertEqual(self.manager.public_bootstrap()["preferences"], {"theme": "dark", "language": "system", "sidebar_collapsed": False})
        self.manager.save_public_preferences("light", "system")
        self.assertTrue(self.manager.update_check_preference(), "saving the theme keeps the update choice")
        with self.assertRaises(Exception):
            self.manager.save_update_preference(1)

    def test_one_automatic_attempt_per_day_survives_restarts(self):
        self.manager.save_update_preference(True)
        self.assertTrue(self.manager.claim_automatic_update_check("2026-12-08"))
        self.assertFalse(self.manager.claim_automatic_update_check("2026-12-08"))
        self.restart()
        self.assertFalse(self.manager.claim_automatic_update_check("2026-12-08"))
        self.assertTrue(self.manager.claim_automatic_update_check("2026-12-09"))
        # A clock set back allows one attempt on that earlier day, never a loop.
        self.assertTrue(self.manager.claim_automatic_update_check("2026-12-07"))
        self.assertFalse(self.manager.claim_automatic_update_check("2026-12-07"))
        self.manager.save_update_preference(False)
        self.assertFalse(self.manager.claim_automatic_update_check("2026-12-10"))
        with self.assertRaises(Exception):
            self.manager.claim_automatic_update_check("2026-13-01")

    def test_invalid_stored_values_read_as_off(self):
        path = self.data / session.PREFERENCES_FILE
        for automatic, last in (("yes", "2026-12-08"), (1, None), (True, "2026-12-8"), (True, 20261208)):
            path.write_text(json.dumps({"format": "pecunia-preferences", "format_version": 1, "theme": "system",
                                        "language": "system", "update_check_automatic": automatic,
                                        "update_check_last_date": last}), encoding="utf-8")
            self.assertEqual(self.manager.update_check_preference(), automatic is True)
            if automatic is True:
                self.assertTrue(self.manager.claim_automatic_update_check("2026-12-08"))


class Http(Private):
    """Real loopback admission of the new routes."""

    def setUp(self):
        super().setUp()
        self.lock = profiles.acquire_instance_lock(self.root / "private")
        self.addCleanup(self.lock.release)
        self.stop = threading.Event()
        self.manager = session.SessionManager(self.lock, stop_requested=self.stop)
        self.addCleanup(self.manager.shutdown)
        self.release = SyntheticRelease()
        self.transport = FakeTransport(self.release.answers())
        self.service = updates.UpdateService(self.manager, self.lock.data_dir, self.stop, channel=channel(),
                                             kind=distribution.PORTABLE, transport=self.transport,
                                             running_version="1.0.0", start_thread=lambda target: target())
        self.token = secrets.token_hex(32)
        self.context = api.ApiContext(self.manager, self.stop, self.token, updates=self.service)
        self.server = app._bind_loopback_server(self.context)
        self.server.timeout = 0.05
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.serve)
        self.thread.start()
        self.addCleanup(self.finish)

    def serve(self):
        try:
            while not self.stop.is_set():
                self.server.handle_request()
        finally:
            self.server.server_close()

    def finish(self):
        self.stop.set()
        self.thread.join(WAIT)
        self.assertFalse(self.thread.is_alive())

    def call(self, path, body=None, *, method="POST", token=True, origin=True):
        headers = {"X-Pecunia-Token": self.token} if token else {}
        if method == "POST":
            headers["Content-Type"] = "application/json"
            if origin:
                headers["Origin"] = f"http://127.0.0.1:{self.port}"
        raw = None if method == "GET" else (body if isinstance(body, bytes) else json.dumps(body or {}).encode())
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=raw, headers=headers)
            response = connection.getresponse()
            data = response.read()
            content_type = response.getheader("Content-Type")
            return response.status, (json.loads(data) if content_type == "application/json" else data), \
                dict(response.getheaders())
        finally:
            connection.close()

    def test_new_routes_keep_token_origin_and_schema_checks(self):
        self.assertEqual(self.call("/api/public/updates", method="GET", token=False)[1]["error"]["code"], "auth.token")
        self.assertEqual(self.call("/api/public/licences", method="GET", token=False)[1]["error"]["code"], "auth.token")
        self.assertEqual(self.call("/api/public/updates/check", {"automatic": False}, origin=False)[0], 403)
        self.assertEqual(self.call("/api/public/updates/check", method="GET")[0], 405)
        self.assertEqual(self.call("/api/public/updates?x=1", method="GET")[0], 404)
        for body in ({}, {"automatic": 0}, {"automatic": False, "url": "https://evil.example/x"}):
            self.assertEqual(self.call("/api/public/updates/check", body)[1]["error"]["code"], "request.invalid")
        for body in ({"offer_id": "x", "url": "https://evil.example"}, {"offer_id": 1}, {"path": "C:/x"}):
            self.assertEqual(self.call("/api/public/updates/download", body)[1]["error"]["code"], "request.invalid")
        self.assertEqual(self.transport.calls, [])

    def test_check_download_and_deliver_through_http(self):
        status, body, _ = self.call("/api/public/updates", method="GET")
        self.assertEqual((status, body["updates"]["check"], body["updates"]["configured"]), (200, None, True))
        status, body, _ = self.call("/api/public/updates/check", {"automatic": False})
        offer = body["updates"]["check"]["offer_id"]
        self.assertEqual(body["updates"]["check"]["status"], "available")
        self.assertEqual(self.call("/api/public/updates/deliver", {"offer_id": offer})[1]["error"]["code"],
                         "update.offer_unavailable")
        self.assertEqual(self.call("/api/public/updates/download", {"offer_id": "f" * 32})[0], 409)
        self.call("/api/public/updates/download", {"offer_id": offer})
        status, data, headers = self.call("/api/public/updates/deliver", {"offer_id": offer})
        self.assertEqual((status, data), (200, self.release.portable))
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertEqual(headers["Content-Disposition"],
                         "attachment; filename*=UTF-8''Pecunia-1.2.0-windows-x64-portable.zip")
        # A portable copy never accepts the installer hand-over, and consent must be explicit.
        self.assertEqual(self.call("/api/public/updates/install", {"offer_id": offer, "consent": False})[1]["error"]["code"],
                         "data.invalid")
        self.assertEqual(self.call("/api/public/updates/install", {"offer_id": offer, "consent": True})[1]["error"]["code"],
                         "update.offer_unavailable")
        self.assertFalse(self.stop.is_set())

    def test_publication_metadata_is_exposed_by_check_and_status_without_extra_network_requests(self):
        listing = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=30"
        for value in ("2026-11-25T23:30:00Z", "invalid date"):
            with self.subTest(published_at=value):
                self.transport.answers[listing] = json.dumps([self.release.entry(published_at=value)]).encode()
                before = len(self.transport.calls)
                status, body, _ = self.call("/api/public/updates/check", {"automatic": False})
                self.assertEqual(status, 200)
                check = body["updates"]["check"]
                self.assertEqual(check["published_at"], value if value == "2026-11-25T23:30:00Z" else None)
                self.assertEqual(check["status"], "available")
                self.assertEqual(self.call("/api/public/updates", method="GET")[1]["updates"]["check"], check)
                self.assertEqual(len(self.transport.calls) - before, 3)

    def test_preference_route_and_bootstrap_about(self):
        status, body, _ = self.call("/api/public/bootstrap", method="GET")
        self.assertEqual(body["about"], {"distribution": "portable", "donation_url": "https://paypal.me/flavioragnotti",
                                         "website_url": "https://stelligera.eu/",
                                         "update_check_automatic": False})
        self.assertEqual(self.call("/api/public/updates/preference", {"automatic": True})[1],
                         {"about": {"update_check_automatic": True}})
        self.assertTrue(self.call("/api/public/bootstrap", method="GET")[1]["about"]["update_check_automatic"])
        status, body, _ = self.call("/api/public/licences", method="GET")
        self.assertEqual(body["documents"][0]["id"], "pecunia")

    def test_the_install_route_stops_the_instance_only_after_preparing_the_installer(self):
        self.service.distribution = distribution.INSTALLED
        self.service._installation_scope = lambda: distribution.CURRENT_USER
        offer = self.call("/api/public/updates/check", {"automatic": False})[1]["updates"]["check"]["offer_id"]
        self.call("/api/public/updates/download", {"offer_id": offer})
        self.context.reserve_upload("restore")
        self.assertEqual(self.call("/api/public/updates/install", {"offer_id": offer, "consent": True})[1]["error"]["code"],
                         "update.busy")
        self.assertFalse(self.stop.is_set())
        self.context.release_upload("restore")
        status, body, _ = self.call("/api/public/updates/install", {"offer_id": offer, "consent": True})
        self.assertEqual((status, body), (202, {}))
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.service.handoff()[0].read_bytes(), self.release.installer)


class RuntimeHandover(Private):
    """main() starts the installer only after app.run released everything.

    Injection: the runtime builds its own UpdateService and ApiContext, so their constructors are wrapped for this
    test to use the synthetic channel and a recording launcher, and to drive the routes' service calls directly."""

    def test_the_installer_starts_after_a_clean_stop_and_never_otherwise(self):
        data = self.root / "data"
        release = SyntheticRelease()
        launched = []
        original = updates.UpdateService.__init__

        def init(service, manager, data_dir, stop_requested, **options):
            original(service, manager, data_dir, stop_requested, channel=channel(), kind=distribution.INSTALLED,
                     transport=FakeTransport(release.answers()), running_version="1.0.0",
                     installation_scope=lambda: distribution.CURRENT_USER,
                     launch=lambda arguments, **o: launched.append((arguments, lock_is_free(), program_mutex_exists())),
                     start_thread=lambda target: target())

        def opener(url):
            # Acts like the browser: check, download and consent, through the service the runtime created.
            def drive():
                context = holder["context"]
                status = context.updates.check(False)
                offer = status["check"]["offer_id"]
                context.updates.start_download(offer)
                context.updates.prepare_installation(offer, context.uploads_idle)
                context.request_stop()
            threading.Thread(target=drive).start()
            return True

        def lock_is_free():
            try:
                profiles.acquire_instance_lock(data).release()
                return True
            except Exception:
                return False

        holder = {}
        original_context = api.ApiContext.__init__

        def context_init(context, *args, **options):
            original_context(context, *args, **options)
            holder["context"] = context

        updates.UpdateService.__init__ = init
        api.ApiContext.__init__ = context_init
        try:
            self.assertEqual(app.main(["--data-dir", str(data)], browser_open=opener), 0)
        finally:
            updates.UpdateService.__init__ = original
            api.ApiContext.__init__ = original_context
        self.assertEqual(len(launched), 1)
        arguments, released, mutex_held = launched[0]
        self.assertEqual(arguments[1:], ["/CURRENTUSER", "/NORESTART"])
        self.assertTrue(released, "the instance lock was released before the installer started")
        self.assertFalse(mutex_held, "the installer's AppMutex check must not see this copy as running")
        self.assertFalse((data / "instance.json").exists(), "the runtime released its descriptor first")
        self.assertEqual(Path(arguments[0]).read_bytes(), release.installer)


if __name__ == "__main__":
    unittest.main()
