#!/usr/bin/env python3
"""Black-box conformance harness for UDP Control Protocol v2.1.

It is a *fake Hub*: it speaks only UDP and the shared contract module, imports
no agent internals, and therefore works against any implementation -- the
reference `sim_uav`, a PX4 bridge, a DJI bridge, anything.

    python3 tools/conformance.py --agent 192.168.1.20:8090 --drone-id px4-01
    python3 tools/conformance.py --agent 127.0.0.1:8090 --loss 0.3 --seed 7
    python3 tools/conformance.py --agent 192.168.1.20:8090 --profile real

Scenarios map 1:1 onto `behavior.md` §10. L1 (schema/vectors) is a separate,
offline gate: `docs/protocol/v2/validate.py`.
"""
import argparse
import heapq
import importlib.util
import json
import math
import random
import select
import socket
import sys
import time
from pathlib import Path

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "sim_uav" / "contract.py"


def _load_contract():
    """Load the shared contract by path: conformance must not import the agent."""
    spec = importlib.util.spec_from_file_location("protocol_contract_v2", CONTRACT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = _load_contract()

RETRANSMIT_INTERVAL_S = 0.075
RETRANSMIT_ATTEMPTS = 4


class Impairment:
    def __init__(self, loss=0.0, latency_ms=0.0, seed=None):
        self.loss = max(0.0, min(1.0, loss))
        self.latency_s = max(0.0, latency_ms) / 1000.0
        self._random = random.Random(seed)
        self.dropped = 0

    def drop(self):
        if self.loss <= 0.0:
            return False
        if self._random.random() < self.loss:
            self.dropped += 1
            return True
        return False

    @property
    def active(self):
        return self.loss > 0.0 or self.latency_s > 0.0

    def delay(self):
        if self.latency_s <= 0.0:
            return 0.0
        return self.latency_s * (0.75 + 0.5 * self._random.random())


class FakeHub:
    def __init__(self, listen_host="0.0.0.0", listen_port=8081, drone_id=None,
                 loss=0.0, latency_ms=0.0, seed=None, verbose=False,
                 timeout_scale=1.0, stop_timeout=2.0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((listen_host, listen_port))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]

        self.drone_id = drone_id
        self.agent_addr = None
        self.session = None
        self.hello = None
        self.hub_session = contract.new_session_id()
        self.sequence = 0
        self.lease_id = None
        self.operator_id = "conformance"

        # Real airframes need longer waits than a point-mass simulator: the
        # profile only changes these two knobs (B418 governs the per-action one).
        self.timeout_scale = timeout_scale
        self.stop_timeout_s = stop_timeout
        self._action_by_id = {}

        self.window_id = None
        self.window_at = 0.0
        self.window_ms = 300  # replaced by hello.timing.window_ms when known
        self.state = None
        self.state_at = 0.0
        self.acks = {}
        self.results = {}
        self.events = []
        self.errors = []
        self.invalid = []
        self.hello_count = 0
        self.window_count = 0
        self.heartbeat_count = 0

        self.impairment = Impairment(loss, latency_ms, seed)
        self.verbose = verbose
        self._delayed_in = []
        self._delayed_out = []
        self._retransmit = {}
        self._timer = 0
        self._next_heartbeat = 0.0
        # On a lossy link a 1 Hz heartbeat can lose two in a row and drop a 3 s
        # lease; B302 sets no upper bound, so a real Hub beats faster there.
        self._heartbeat_period = 0.5 if loss > 0.0 else 1.0
        self.heartbeat_enabled = True

    # -- receive path ------------------------------------------------------

    def _receive(self):
        while True:
            try:
                raw, address = self.sock.recvfrom(4096)
            except BlockingIOError:
                return
            except OSError:
                return
            if self.impairment.drop():
                continue
            delay = self.impairment.delay()
            if delay > 0.0:
                self._timer += 1
                heapq.heappush(self._delayed_in,
                               (time.monotonic() + delay, self._timer, raw, address))
                continue
            self._ingest(raw, address)

    def _flush_delayed(self, now):
        while self._delayed_in and self._delayed_in[0][0] <= now:
            _, _, raw, address = heapq.heappop(self._delayed_in)
            self._ingest(raw, address)
        while self._delayed_out and self._delayed_out[0][0] <= now:
            _, _, raw, address = heapq.heappop(self._delayed_out)
            self.sock.sendto(raw, address)

    def _ingest(self, raw, address):
        ok, layer, reason, message = contract.classify(raw)
        if not ok:
            self.invalid.append((layer, reason))
            return
        kind, data = message["type"], message["data"]
        if kind == "hello":
            self.hello = data
            self.hello_count += 1
            timing = data.get("timing") or {}
            if isinstance(timing.get("window_ms"), int):
                self.window_ms = timing["window_ms"]
            if self.drone_id is None:
                self.drone_id = message["drone_id"]
            self.session = message["session_id"]
            self.agent_addr = address
            return
        if self.agent_addr is not None and address != self.agent_addr:
            return
        if kind == "window":
            self.window_id = data["window_id"]
            self.window_at = time.monotonic()
            self.window_count += 1
        elif kind == "state":
            self.state = data
            self.state_at = time.monotonic()
        elif kind == "ack":
            self.acks[data["id"]] = data
            self._retransmit.pop(data["id"], None)
        elif kind == "result":
            self.results[data["id"]] = data
            self._retransmit.pop(data["id"], None)
        elif kind == "event":
            self.events.append(data)
        elif kind == "error":
            self.errors.append(data)

    # -- send path ---------------------------------------------------------

    def send(self, kind, data):
        assert self.agent_addr is not None, "no hello received yet"
        self.sequence = self.sequence % contract.MAX_SEQUENCE + 1
        payload = dict(data)
        if kind in ("heartbeat", "authority", "command", "velocity"):
            payload.setdefault("target_session_id", self.session)
        message = contract.build(kind, self.drone_id, self.hub_session, self.sequence,
                                 int(time.time() * 1000), payload)
        contract.check_schema(message)
        contract.check_semantics(message)
        raw = contract.encode(message)
        self._transmit(raw)
        # B404 burst retransmission reuses the identical bytes, hence the same
        # window. On a slow/impaired link that burst can arrive after the window
        # expires and turn a good request into WINDOW_EXPIRED, so the harness
        # relies on operator-level retries with a fresh window instead.
        if kind in ("command", "authority") and not self.impairment.active:
            self._retransmit[payload["id"]] = [raw, 1, time.monotonic()]
        return message

    def _transmit(self, raw):
        if self.agent_addr is None:
            return
        if self.impairment.drop():
            return
        delay = self.impairment.delay()
        if delay > 0.0:
            self._timer += 1
            heapq.heappush(self._delayed_out,
                           (time.monotonic() + delay, self._timer, raw, self.agent_addr))
        else:
            self.sock.sendto(raw, self.agent_addr)

    def _retransmit_due(self, now):
        for request_id, entry in list(self._retransmit.items()):
            raw, attempts, last_at = entry
            if attempts >= RETRANSMIT_ATTEMPTS:
                continue
            if now - last_at >= RETRANSMIT_INTERVAL_S:
                self._transmit(raw)
                entry[1] = attempts + 1
                entry[2] = now

    # -- helpers -----------------------------------------------------------

    def poll(self, duration, heartbeat=True):
        end = time.monotonic() + duration
        while True:
            now = time.monotonic()
            self._flush_delayed(now)
            self._retransmit_due(now)
            self._maybe_heartbeat(now, heartbeat)
            remaining = end - now
            if remaining <= 0:
                return
            ready, _, _ = select.select([self.sock], [], [], min(remaining, 0.01))
            if ready:
                self._receive()

    def _maybe_heartbeat(self, now, enabled):
        if not enabled or not self.heartbeat_enabled or self.agent_addr is None:
            return
        if now < self._next_heartbeat:
            return
        self._next_heartbeat = now + self._heartbeat_period
        self.heartbeat()

    def heartbeat(self, window_id=None, lease_id=None):
        """One heartbeat; ``window_id`` may deliberately be a rotated-away id."""
        self.heartbeat_count += 1
        self.send("heartbeat", {
            "window_id": self.window_id if window_id is None else window_id,
            "lease_id": self.lease_id if lease_id is None else lease_id,
        })

    def wait(self, predicate, timeout, what="condition"):
        deadline = time.monotonic() + timeout
        self.poll(0.01)  # observe before concluding, never trust a stale snapshot
        while time.monotonic() < deadline:
            if predicate():
                return True
            self.poll(0.01)
        if predicate():
            return True
        raise AssertionError("timed out after %.1fs waiting for %s" % (timeout, what))

    def wait_hello(self, timeout=10.0):
        self.wait(lambda: self.agent_addr is not None, timeout, "hello")
        return self.hello

    def fresh_window(self, max_wait=1.5):
        """Return a window id that is certainly still inside its validity box.

        The margin shrinks with the agent's declared window length: a 300 ms box
        crossed by two impaired hops leaves little room, so we demand a much
        younger window than "not expired yet".
        """
        max_age = min(0.10, self.window_ms / 3000.0)
        deadline = time.monotonic() + max_wait
        while self.window_id is None or time.monotonic() - self.window_at > max_age:
            if time.monotonic() > deadline:
                raise AssertionError("no receive window arrived within %.1fs" % max_wait)
            self.poll(0.01)
        return self.window_id

    def grant(self, request_id=None, ttl_ms=3000, lease_id=None):
        self.lease_id = lease_id or contract.new_uuid()
        request_id = request_id or contract.new_request_id("a")
        self.send("authority", {
            "id": request_id,
            "op": "grant",
            "operator_id": self.operator_id,
            "lease_id": self.lease_id,
            "lease_ttl_ms": ttl_ms,
            "window_id": self.fresh_window(),
        })
        return request_id

    def command_result(self, action, params=None, kind=None, timeout=8.0, **kwargs):
        """Send a command and return whatever verdict comes back.

        Keeps the same id while resending: use it where the expected answer is a
        rejection, so a lost datagram does not turn the scenario into a timeout.
        """
        request_id = contract.new_request_id("c")
        self._action_by_id[request_id] = action
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.results.get(request_id)
            if result is not None:
                return result
            self.command(action, params, kind=kind, request_id=request_id, **kwargs)
            self.poll(0.2)
        raise AssertionError("no result for %s within %.1fs" % (request_id, timeout))

    def grant_and_wait(self, timeout=8.0):
        lease = contract.new_uuid()
        self.lease_id = lease

        def build(request_id):
            return {
                "target_session_id": self.session,
                "id": request_id,
                "op": "grant",
                "operator_id": self.operator_id,
                "lease_id": lease,
                "lease_ttl_ms": 3000,
                "window_id": self.fresh_window(),
            }

        result = self.request_until_result(
            "authority", build, lambda: contract.new_request_id("a"), timeout)
        assert result["status"] in ("success", "already_satisfied"), result
        return lease

    def revoke(self, request_id=None):
        request_id = request_id or contract.new_request_id("a")
        self.send("authority", {
            "id": request_id,
            "op": "revoke",
            "lease_id": self.lease_id,
            "window_id": self.fresh_window(),
        })
        return request_id

    def command(self, action, params=None, kind=None, request_id=None,
                window_id=None, lease_id=None, extra=None):
        request_id = request_id or contract.new_request_id("c")
        data = {
            "id": request_id,
            "kind": kind or ("task" if action == "goto" else "discrete"),
            "action": action,
            "params": params if params is not None else {},
            "window_id": window_id or self.fresh_window(),
            "lease_id": self.lease_id if lease_id is None else lease_id,
        }
        if extra:
            data.update(extra)
        self._action_by_id[request_id] = action
        self.send("command", data)
        return request_id

    def velocity(self, forward=0.0, right=0.0, up=0.0, yaw_rate=0.0,
                 window_id=None, lease_id=None):
        self.send("velocity", {
            "window_id": window_id if window_id is not None else self.fresh_window(),
            "lease_id": self.lease_id if lease_id is None else lease_id,
            "forward_m_s": forward,
            "right_m_s": right,
            "up_m_s": up,
            "yaw_rate_deg_s": yaw_rate,
        })

    def action_timeout_s(self, action, default_s=8.0):
        """Result deadline the agent declared for this action (B418)."""
        capabilities = (self.hello or {}).get("capabilities", {})
        capability = capabilities.get(action)
        timeout_ms = capability.get("timeout_ms") if isinstance(capability, dict) else None
        if (isinstance(timeout_ms, int) and not isinstance(timeout_ms, bool)
                and 1000 <= timeout_ms <= 120000):
            base = timeout_ms / 1000.0
        else:
            base = default_s
        return base * self.timeout_scale

    def expect(self, request_id, timeout=None):
        action = self._action_by_id.get(request_id)
        if timeout is None:
            timeout = self.action_timeout_s(action) + 2.0 if action else 12.0
        self.wait(lambda: request_id in self.results, timeout,
                  "result for %s" % request_id)
        return self.results[request_id]

    def request_until_result(self, kind, build, new_id, timeout):
        """Operator-level retry: resend until it answers.

        Two loss classes need different handling:

        * the datagram never arrived -> resend the *same* id; B401 makes the
          agent replay its cached result instead of executing twice;
        * it arrived too late and was refused with ``WINDOW_EXPIRED`` -> that
          attempt had no effect at all (B203), so the retry must use a **new
          id**: the old id is now cached as rejected and can never succeed.
        """
        request_id = new_id()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.results.get(request_id)
            if result is not None:
                if result["code"] != "WINDOW_EXPIRED":
                    return result
                request_id = new_id()
                continue
            self.send(kind, build(request_id))
            self.poll(0.2)
        raise AssertionError("no result for %s within %.1fs" % (request_id, timeout))

    def command_until(self, action, params=None, kind=None, timeout=None, extra=None):
        """Send one command and wait for its result, re-sending on loss."""
        if timeout is None:
            timeout = self.action_timeout_s(action) + 2.0
        resolved_kind = kind or ("task" if action == "goto" else "discrete")

        def build(request_id):
            self._action_by_id[request_id] = action
            payload = {
                "target_session_id": self.session,
                "id": request_id,
                "kind": resolved_kind,
                "action": action,
                "params": params if params is not None else {},
                "window_id": self.fresh_window(),
                "lease_id": self.lease_id,
            }
            if extra:
                payload.update(extra)
            return payload

        return self.request_until_result(
            "command", build, lambda: contract.new_request_id("c"), timeout)

    def facts(self):
        return (self.state or {}).get("facts", {})

    def pose(self):
        return (self.state or {}).get("pose", {})

    def altitude(self):
        return self.facts().get("relative_altitude_m") or 0.0

    def speed(self):
        velocity = self.pose().get("velocity_enu_m_s") or {}
        return math.sqrt(sum(float(velocity.get(axis) or 0.0) ** 2
                             for axis in ("east", "north", "up")))

    def position(self):
        return self.pose().get("position_enu_m") or {}

    def event_codes(self):
        return [event["code"] for event in self.events]

    def wait_state(self, predicate, timeout, what="state"):
        self.wait(lambda: self.state is not None and predicate(self.state), timeout, what)
        return self.state

    # -- lifecycle recipes -------------------------------------------------

    def reset_to_ground(self, timeout=25.0):
        """Bring a possibly flying vehicle back to a known disarmed ground state.

        Waits use the agent's declared ``timeout_ms`` (B418) so a real airframe
        that needs 20 s to land is not failed by a hard-coded 8 s.
        """
        self.wait(lambda: self.state is not None, timeout, "first state")
        self.grant_and_wait(timeout)
        land_timeout = self.action_timeout_s("land") + 2.0
        if self.facts().get("in_air"):
            self.command_until("land", timeout=land_timeout)
        self.poll(0.2)
        if self.facts().get("armed"):
            self.command_until("disarm", timeout=self.action_timeout_s("disarm") + 2.0)
        self.wait(lambda: not self.facts().get("in_air"), land_timeout, "on the ground")

    def arm_and_takeoff(self, altitude=3.0, timeout=20.0):
        result = self.command_until("arm", timeout=self.action_timeout_s("arm") + 2.0)
        assert result["status"] in ("success", "already_satisfied"), result
        result = self.command_until("takeoff", {"relative_altitude_m": altitude},
                                    timeout=self.action_timeout_s("takeoff") + 2.0)
        assert result["status"] == "success", result
        self.wait(lambda: self.facts().get("in_air") is True,
                  max(5.0, timeout), "airborne")
        return result


# ---------------------------------------------------------------- scenarios


def scenario_01_handshake(hub):
    hello = hub.wait_hello(10.0)
    assert "role" in hello and hello["role"] == "vehicle_agent", hello
    capabilities = hello["capabilities"]
    for action in ("arm", "takeoff", "land", "abort"):
        assert action in capabilities, "hello must declare %s" % action
    assert "facts" in hello["reports"] and "pose" in hello["reports"], hello["reports"]

    hub.wait(lambda: hub.window_id is not None, 3.0, "first window")
    hub.poll(1.2)
    assert hub.window_count >= 5, "windows must arrive at ~10 Hz, saw %d in 1.2s" % hub.window_count
    assert hub.heartbeat_count >= 1, "hub sent no heartbeat"

    hub.fresh_window()
    hub.poll(0.15)
    assert hub.session is not None
    assert hub.state is not None, "agent sent no state"
    assert "facts" in hub.state and "pose" in hub.state, sorted(hub.state)
    assert hub.invalid == [], hub.invalid[:3]
    return "hello + windows (%.1f Hz) + heartbeat + state" % (hub.window_count / 1.2)


def scenario_02_no_lease(hub):
    hub.reset_to_ground()
    hub.lease_id = contract.new_uuid()  # not granted
    result = hub.command_result("arm")
    assert result["status"] == "rejected", result
    assert result["code"] in ("LEASE_NOT_HELD", "LEASE_INVALID"), result
    hub.lease_id = None
    return "rejected with %s" % result["code"]


def scenario_03_expired_window(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    armed_before = hub.facts().get("armed")
    # The stale window id is the whole premise, so it must be re-sent unchanged;
    # the id stays fixed too, and B401 makes the agent replay the same verdict.
    result = hub.command_result("arm", window_id=contract.new_uuid())
    assert result["status"] == "rejected" and result["code"] == "WINDOW_EXPIRED", result
    hub.poll(0.3)
    assert hub.facts().get("armed") == armed_before, "rejected command changed state"
    return "WINDOW_EXPIRED and no state change"


def scenario_04_dedup(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.command_until("arm")
    hub.wait(lambda: hub.facts().get("armed") is True, 5.0, "armed")
    window = hub.fresh_window()
    request_id = contract.new_request_id("c")
    before = hub.event_codes().count("TAKEOFF_STARTED")
    hub.command("takeoff", {"relative_altitude_m": 2.0},
                request_id=request_id, window_id=window)
    hub.command("takeoff", {"relative_altitude_m": 2.0},
                request_id=request_id, window_id=window)

    # Re-send the identical request until its answer survives the link; the
    # agent must replay the same result instead of flying a second takeoff.
    deadline = time.monotonic() + 20.0
    while request_id not in hub.results and time.monotonic() < deadline:
        hub.command("takeoff", {"relative_altitude_m": 2.0}, request_id=request_id)
        hub.poll(0.2)
    result = hub.expect(request_id, 5.0)
    assert result["status"] == "success", result
    started = hub.event_codes().count("TAKEOFF_STARTED") - before
    # Events are best effort (B601): on a lossy link the single event may never
    # arrive, so only a clean link is required to have seen exactly one.
    if not hub.impairment.loss:
        assert started == 1, "identical retransmission executed %d times" % started
    else:
        assert started <= 1, "identical retransmission executed %d times" % started
    hub.wait(lambda: abs(hub.altitude() - 2.0) < 0.3, 5.0, "altitude settles")
    return "one execution, one result"


def scenario_05_conflict(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.command_until("arm")
    hub.wait(lambda: hub.facts().get("armed") is True, 5.0, "armed")
    window = hub.fresh_window()
    request_id = contract.new_request_id("c")
    hub.command("takeoff", {"relative_altitude_m": 2.0},
                request_id=request_id, window_id=window)

    # The conflict premise needs the baseline request to have landed: if that
    # datagram is lost, the "different payload" would simply be a fresh request.
    deadline = time.monotonic() + 6.0
    while (request_id not in hub.acks and request_id not in hub.results
           and time.monotonic() < deadline):
        hub.command("takeoff", {"relative_altitude_m": 2.0}, request_id=request_id)
        hub.poll(0.2)
    assert request_id in hub.acks or request_id in hub.results, \
        "baseline takeoff was never accepted"

    def conflict_seen():
        return [data for data in hub.results.values()
                if data["id"] == request_id and data["code"] == "REQUEST_CONFLICT"]

    # The conflicting request may itself be dropped; keep re-sending it (same id,
    # same different payload) until the conflict answer survives the link.
    deadline = time.monotonic() + 8.0
    while not conflict_seen() and time.monotonic() < deadline:
        hub.command("takeoff", {"relative_altitude_m": 3.0},
                    request_id=request_id, window_id=window)
        hub.poll(0.2)
    assert conflict_seen(), "no REQUEST_CONFLICT for same id with a different payload"
    hub.expect(request_id, 10.0)
    return "same id + different payload rejected"


def scenario_06_actions(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    seen = []
    for action, params in (("arm", {}), ("takeoff", {"relative_altitude_m": 2.5}),
                           ("velocity", {"op": "start"}), ("velocity", {"op": "stop"}),
                           ("goto", {"position": {"frame": "enu", "east_m": 3.0,
                                                  "north_m": 0.0, "up_m": 2.5}}),
                           ("abort", {}), ("land", {}), ("disarm", {})):
        if action == "velocity" and params["op"] == "start":
            hub.wait(lambda: hub.facts().get("control", {}).get("ready") is True,
                     15.0, "velocity control ready")
        result = hub.command_until(action, params, timeout=30.0)
        assert result["status"] in ("success", "already_satisfied"), (action, result)
        seen.append("%s:%s" % (action, result["status"]))
        if action == "velocity" and params["op"] == "start":
            hub.wait(lambda: hub.facts().get("control", {}).get("active") is True,
                     5.0, "velocity channel open")
        if action == "takeoff":
            hub.wait(lambda: hub.facts().get("in_air") is True, 5.0, "airborne")
    hub.wait(lambda: not hub.facts().get("in_air"), 10.0, "landed")
    return ", ".join(seen)


def scenario_07_task(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.arm_and_takeoff(2.5)
    hub.wait(lambda: hub.facts().get("control", {}).get("ready") is True, 10.0,
             "velocity control ready")
    start = hub.position()
    target = {"frame": "enu",
              "east_m": float(start.get("east") or 0.0) + 12.0,
              "north_m": float(start.get("north") or 0.0) + 6.0,
              "up_m": 2.5}
    request_id = contract.new_request_id("c")

    def send_goto():
        hub._action_by_id[request_id] = "goto"
        hub.command("goto", {"position": target, "speed_m_s": 2.0},
                    request_id=request_id)

    send_goto()
    # A lost goto means no task ever starts; re-sending the same id is safe
    # (the agent dedups) and keeps the check about progress, not about luck.
    deadline = time.monotonic() + 8.0
    while (hub.state or {}).get("task") is None and time.monotonic() < deadline:
        send_goto()
        hub.poll(0.3)

    percents, last_at = [], time.monotonic()
    while request_id not in hub.results:
        hub.poll(0.05)
        task = (hub.state or {}).get("task")
        if task is not None:
            gap = time.monotonic() - last_at
            assert gap <= 2.0, "state.task went quiet for %.2fs" % gap
            last_at = time.monotonic()
            percent = float(task["percent"])
            assert task["phase"] in ("starting", "executing", "finishing"), task
            assert percent <= 100.0, task
            if percents:
                assert percent >= percents[-1] - 0.5, "percent went backwards: %s -> %s" % (
                    percents[-1], percent)
            if percent >= 100.0:
                assert task["phase"] == "finishing", task
            percents.append(percent)
    result = hub.expect(request_id, 5.0)
    assert result["status"] == "success", result
    assert percents, "no state.task was ever reported"
    # 100 % only exists in the finishing phase and may never be sampled at 10 Hz;
    # what matters is that progress advanced monotonically and the task arrived.
    assert max(percents) >= 80.0, "progress stalled at %.1f%%" % max(percents)
    return "%d progress samples, last %.0f%%" % (len(percents), max(percents))


def scenario_08_abort(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.arm_and_takeoff(2.5)
    start = hub.position()
    request_id = contract.new_request_id("c")
    payload = {"position": {"frame": "enu",
                            "east_m": float(start.get("east") or 0.0) + 90.0,
                            "north_m": 0.0, "up_m": 2.5},
               "speed_m_s": 3.0}

    def send_goto():
        hub._action_by_id[request_id] = "goto"
        hub.command("goto", payload, request_id=request_id)

    send_goto()
    deadline = time.monotonic() + 8.0
    while (hub.state or {}).get("task") is None and time.monotonic() < deadline:
        send_goto()
        hub.poll(0.3)
    assert (hub.state or {}).get("task") is not None, "no task started"
    hub.poll(1.0)
    hub.command_until("abort")
    # The cancelled result may be lost; replaying the goto id asks the agent for
    # its cached result, it does not restart the task.
    deadline = time.monotonic() + 8.0
    while request_id not in hub.results and time.monotonic() < deadline:
        send_goto()
        hub.poll(0.3)
    result = hub.expect(request_id, 5.0)
    assert result["status"] == "cancelled", result
    assert result["code"] == "TASK_PREEMPTED", result
    hub.wait(lambda: hub.speed() < 0.2, hub.stop_timeout_s, "vehicle stopped")
    assert hub.facts().get("control", {}).get("active") is False
    assert (hub.state or {}).get("task") is None, "task block still reported after cancel"
    return "cancelled, stopped at %.2f m/s" % hub.speed()


def scenario_09_lease_expiry(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.arm_and_takeoff(2.5)
    hub.wait(lambda: hub.facts().get("control", {}).get("ready") is True, 10.0, "ready")
    start_result = hub.command_until("velocity", {"op": "start"})
    assert start_result["status"] == "success", start_result
    hub.wait(lambda: hub.facts().get("control", {}).get("active") is True, 3.0,
             "velocity channel open")

    # Keep streaming so the stop can only be caused by the lease expiring, not
    # by the stale-sample watchdog (B802), which is tested separately.
    hub.heartbeat_enabled = False
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            # State is the authoritative signal (10 Hz); the AUTHORITY_LOST
            # event is best effort (B601) and may be lost on a bad link.
            if hub.facts().get("control", {}).get("active") is False:
                break
            hub.velocity(forward=1.5)
            hub.poll(0.1)
        assert hub.facts().get("control", {}).get("active") is False, \
            "lease never expired within 8s of the last heartbeat"
        if not hub.impairment.loss:
            assert "AUTHORITY_LOST" in hub.event_codes(), \
                "lease expired without an AUTHORITY_LOST event"
        hub.poll(0.3)
        moving_before = hub.speed()
        hub.wait(lambda: hub.speed() < 0.2, hub.stop_timeout_s,
                 "velocity zeroed after lease loss")
        result = hub.command_result("arm")
        assert result["status"] == "rejected", result
        assert result["code"] in ("LEASE_NOT_HELD", "LEASE_INVALID"), result
    finally:
        hub.heartbeat_enabled = True
        hub.poll(0.2)
    return "streaming at %.2f m/s, stopped, then %s" % (moving_before, result["code"])


def scenario_10_out_of_range(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    hub.arm_and_takeoff(2.5)
    hub.wait(lambda: hub.facts().get("control", {}).get("ready") is True, 10.0, "ready")
    hub.command_until("velocity", {"op": "start"})

    before = hub.position()
    errors_before = len(hub.errors)

    def range_error_seen():
        return any(error["code"] == "OUT_OF_RANGE"
                   for error in hub.errors[errors_before:])

    # The OUT_OF_RANGE error is rate limited and may be dropped, so keep
    # sending over-limit samples until one report survives the link.
    deadline = time.monotonic() + 6.0
    while not range_error_seen() and time.monotonic() < deadline:
        hub.velocity(forward=25.0)
        hub.poll(0.1)
    hub.poll(0.3)
    moved = math.hypot(float(hub.position().get("east") or 0.0) - float(before.get("east") or 0.0),
                       float(hub.position().get("north") or 0.0) - float(before.get("north") or 0.0))
    assert moved < 0.5, "over-limit velocity moved the vehicle %.2f m (it was clamped!)" % moved
    # The OUT_OF_RANGE report is rate limited to 1/s and is a bare error (no
    # retransmission), so on a lossy link it may legitimately never arrive; the
    # safety property (no motion) is asserted above either way.
    if not hub.impairment.loss:
        assert range_error_seen(), "no OUT_OF_RANGE error for the over-limit sample"

    result = hub.command_result("goto", {"position": {"frame": "enu", "east_m": 900.0,
                                                      "north_m": 0.0, "up_m": 2.5}})
    assert result["status"] == "rejected" and result["code"] == "OUT_OF_RANGE", result

    # v2.1: if the agent publishes a goto altitude envelope, aim outside it.
    capabilities = (hub.hello or {}).get("capabilities", {})
    span = (capabilities.get("goto") or {}).get("relative_altitude_m")
    altitude_note = ""
    if isinstance(span, dict) and isinstance(span.get("max"), (int, float)):
        result = hub.command_result("goto", {
            "position": {"frame": "enu", "east_m": 2.0, "north_m": 0.0,
                         "up_m": float(span["max"]) + 10.0}})
        assert result["status"] == "rejected", result
        assert result["code"] == "OUT_OF_RANGE", result
        altitude_note = "; over-limit altitude %.0f m refused" % (float(span["max"]) + 10.0)
    return ("no motion (%.2f m); over-limit sample and over-limit goto both refused%s"
            % (moved, altitude_note))


def scenario_11_reconnect(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    old_lease = hub.lease_id
    hub.heartbeat_enabled = False
    hello_before = hub.hello_count
    hub.wait(lambda: hub.hello_count > hello_before, 8.0,
             "agent to re-send hello after 3s of silence")
    hub.heartbeat_enabled = True
    hub.poll(0.3)
    new_lease = hub.grant_and_wait()
    assert new_lease != old_lease
    hub.command_until("arm")
    hub.wait(lambda: hub.facts().get("armed") is True, 5.0, "armed with the new lease")
    result = hub.command_result("arm", lease_id=old_lease)
    assert result["status"] == "rejected", result
    assert result["code"] in ("LEASE_INVALID", "LEASE_NOT_HELD"), result
    return "re-hello seen, old lease rejected with %s" % result["code"]


def scenario_12_extension(hub):
    hub.reset_to_ground()
    hub.grant_and_wait()
    result = hub.command_until("arm", extra={"x-vendor-note": "ignored by contract"})
    assert result["status"] in ("success", "already_satisfied"), result
    hub.poll(0.2)
    assert hub.invalid == [], "an unknown data field made the agent reject a message"

    # v2.1: a well-formed but undeclared vendor action is a normal refusal,
    # not a malformed datagram (B704).
    probe = hub.command_result("x-probe-noop", {"reason": "conformance"},
                               kind="discrete")
    assert probe["status"] == "rejected", probe
    assert probe["code"] == "UNSUPPORTED_ACTION", probe

    # ...and an event/state that carry x- names must not be rejected either.
    declared = (hub.hello or {}).get("reports", [])
    note = ""
    if any(group.startswith("x-") for group in declared):
        note = " (agent declares x- report groups)"
    return "x- field ignored, arm accepted, undeclared x- action refused%s" % note


SCENARIOS = [
    ("01 handshake", scenario_01_handshake),
    ("02 no lease", scenario_02_no_lease),
    ("03 expired window", scenario_03_expired_window),
    ("04 duplicate request", scenario_04_dedup),
    ("05 id conflict", scenario_05_conflict),
    ("06 seven actions", scenario_06_actions),
    ("07 goto task", scenario_07_task),
    ("08 abort task", scenario_08_abort),
    ("09 lease expiry", scenario_09_lease_expiry),
    ("10 out of range", scenario_10_out_of_range),
    ("11 reconnect", scenario_11_reconnect),
    ("12 x- extension", scenario_12_extension),
]


def run_scenarios(hub, drone_id=None, only=None, verbose=False):
    """Drive the 12 scenarios against an already-bound :class:`FakeHub`."""
    results = []
    hub.poll(0.01)
    hub.wait_hello(15.0)
    if drone_id is not None and hub.drone_id != drone_id:
        print("FAIL  handshake: agent identifies as %r, expected %r"
              % (hub.drone_id, drone_id))
        return False, []
    hub.poll(0.3)
    for name, function in SCENARIOS:
        if only and not any(token in name for token in only):
            continue
        hub.heartbeat_enabled = True
        started = time.monotonic()
        try:
            detail = function(hub) or ""
            ok, error = True, ""
        except AssertionError as exc:
            ok, error = False, str(exc)
        except Exception as exc:  # noqa: BLE001 - a crash is a failed scenario
            ok, error = False, "%s: %s" % (type(exc).__name__, exc)
        elapsed = time.monotonic() - started
        results.append((name, ok, detail, error, elapsed))
        print("%s  %-20s %6.1fs  %s" % ("PASS" if ok else "FAIL", name, elapsed,
                                        detail if ok else error))
    if hub.invalid:
        print("note: %d invalid datagrams from the agent, e.g. %s"
              % (len(hub.invalid), hub.invalid[0]))
    passed = sum(1 for _, ok, _, _, _ in results if ok)
    print("\n%d/%d scenarios passed" % (passed, len(results)))
    return passed == len(results) and bool(results), results


def run(agent_addr, drone_id=None, listen=("0.0.0.0", 8081), loss=0.0,
        latency_ms=0.0, seed=None, only=None, verbose=False, timeout_scale=1.0,
        stop_timeout=2.0):
    host, port = listen
    hub = FakeHub(listen_host=host, listen_port=port, drone_id=drone_id,
                  loss=loss, latency_ms=latency_ms, seed=seed, verbose=verbose,
                  timeout_scale=timeout_scale, stop_timeout=stop_timeout)
    try:
        return run_scenarios(hub, drone_id=drone_id, only=only, verbose=verbose)
    finally:
        hub.sock.close()


def parse_endpoint(text):
    host, _, port = text.rpartition(":")
    if not host:
        host = "127.0.0.1"
    return host, int(port)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", required=True, help="agent address host:port")
    parser.add_argument("--drone-id", help="expected drone_id (optional)")
    parser.add_argument("--listen", default="0.0.0.0:8081",
                        help="address the fake hub binds (default 0.0.0.0:8081)")
    parser.add_argument("--loss", type=float, default=0.0,
                        help="drop this fraction of packets, both directions")
    parser.add_argument("--latency-ms", type=float, default=0.0,
                        help="delay packets by this many milliseconds (+-25%%)")
    parser.add_argument("--seed", type=int, default=None,
                        help="seed for deterministic impairment")
    parser.add_argument("--only", action="append", default=None,
                        help="run only scenarios whose name contains this token")
    parser.add_argument("--profile", choices=("sim", "real"), default="sim",
                        help="'real' loosens the waits for an actual airframe "
                             "(stop_timeout=5, timeout_scale=1.5)")
    parser.add_argument("--timeout-scale", type=float, default=None,
                        help="multiply every declared action timeout (default 1.0)")
    parser.add_argument("--stop-timeout", type=float, default=None,
                        help="seconds allowed to coast to a stop after abort/lease "
                             "loss (default 2.0, 'real' profile: 5.0)")
    parser.add_argument("--json", help="write the report as JSON to this path")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    # Profile first, explicit flags win.
    defaults = {"sim": {"stop_timeout": 2.0, "timeout_scale": 1.0},
                "real": {"stop_timeout": 5.0, "timeout_scale": 1.5}}[args.profile]
    stop_timeout = args.stop_timeout if args.stop_timeout is not None else defaults["stop_timeout"]
    timeout_scale = (args.timeout_scale if args.timeout_scale is not None
                     else defaults["timeout_scale"])

    # The agent dials us, so our address has to be reachable; --agent is only
    # used to report where it should be configured to point.
    ok, results = run(
        agent_addr=parse_endpoint(args.agent),
        drone_id=args.drone_id,
        listen=parse_endpoint(args.listen),
        loss=args.loss,
        latency_ms=args.latency_ms,
        seed=args.seed,
        only=args.only,
        verbose=args.verbose,
        timeout_scale=timeout_scale,
        stop_timeout=stop_timeout,
    )
    if args.json:
        Path(args.json).write_text(json.dumps(
            {"agent": args.agent, "loss": args.loss, "latency_ms": args.latency_ms,
             "seed": args.seed, "profile": args.profile,
             "timeout_scale": timeout_scale, "stop_timeout": stop_timeout,
             "scenarios": [{"name": name, "ok": ok, "detail": detail,
                            "error": error, "seconds": round(elapsed, 2)}
                           for name, ok, detail, error, elapsed in results]},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
