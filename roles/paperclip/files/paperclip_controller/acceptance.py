# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the packaged controller using only temporary local state."""

import json
import os
import secrets
import tempfile
from pathlib import Path

from .controller_run_contract import Admission, require
from .office_status import OfficeStatus
from .service import Controller, tick


def run_acceptance() -> dict[str, bool]:
    require(os.getuid() != 0, "Require unprivileged local acceptance")
    with tempfile.TemporaryDirectory(prefix="paperclip-acceptance-") as directory:
        root = Path(directory).resolve()
        root.chmod(0o700)
        registry = {"test-agent": "test-project"}
        token = secrets.token_hex(32)
        request = {"agentId": "test-agent", "runId": "test-run", "fixture": "synthetic"}
        office_dir = root / "office"
        office_dir.mkdir(mode=0o700)
        office = OfficeStatus(office_dir, {"test-agent": "probe-controller"})
        controller = Controller(root, registry, token, office)
        try:
            require(
                not controller.authorize(["Bearer invalid"]),
                "Invalid authentication accepted",
            )
            require(
                controller.authorize(["Bearer " + token]),
                "Valid authentication rejected",
            )
            status, body = controller.probe(request)
            require(
                status == 200
                and body["state"] == "succeeded"
                and body["workerAuthorized"] is False,
                "Probe did not succeed",
            )
            observation_file = office_dir / "observations.json"
            observation_bytes = observation_file.read_bytes()
            observations = json.loads(observation_bytes)
            require(
                set(observations) == {"probe-controller"}
                and set(observations["probe-controller"]) == {"state", "observed_at"}
                and observations["probe-controller"]["state"] == "succeeded",
                "Office status publication failed",
            )
            require(
                controller.probe(request) == (status, body), "Replay changed result"
            )
            require(
                observation_file.read_bytes() == observation_bytes,
                "Replay refreshed office observation",
            )
            require(
                [row["state"] for row in controller.store.audit()]
                == ["queued", "running", "succeeded"],
                "Unexpected audit history",
            )
            try:
                controller.probe({**request, "fixture": "worker"})
            except ValueError:
                pass
            else:
                raise ValueError("Unsupported task was not rejected")
            now = tick()
            controller.store.admit(
                registry,
                Admission("test-agent", "pending", {"fixture": "synthetic"}),
                now,
                now + 30,
            )
        finally:
            controller.close()
        recovered = Controller(root, registry, token)
        try:
            require(
                recovered.probe(request)[0] == 200, "Committed result lost on restart"
            )
            require(
                recovered.probe({**request, "runId": "pending"})[0] == 504,
                "Incomplete job was not expired",
            )
        finally:
            recovered.close()
    return {
        "authentication": True,
        "scope": True,
        "durability": True,
        "idempotency": True,
        "restartRecovery": True,
        "officeProbeStatus": True,
        "workerAuthorized": False,
    }


if __name__ == "__main__":
    print(json.dumps(run_acceptance(), sort_keys=True))
