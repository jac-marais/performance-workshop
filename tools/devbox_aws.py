#!/usr/bin/env python3
"""Optional remote Linux x86_64 EC2 benchmark devbox manager over AWS SSM.

Reads per-machine defaults from git-ignored `local/runner-config.json` (never committed).
Machines without remote AWS access simply omit `local/runner-config.json` and run locally.

Safety guarantees:
  - Zero inbound security-group ports (access exclusively via AWS SSM Session Manager).
  - Automatic self-termination via `shutdown -P +<ttl_minutes>` + `InstanceInitiatedShutdownBehavior=terminate`.
  - Isolated VPC/subnet/SG tagged `perf-workshop-devbox=true` so it never collides with cluster VPCs.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("local/runner-config.json")


def _load_config(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"backend": "local"}


def _save_config(path: Path, cfg: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _aws(profile: str | None, region: str, args: list[str], *, timeout: int = 30) -> Any:
    cmd = ["aws"]
    if profile:
        cmd.extend(["--profile", profile])
    cmd.extend(["--region", region, *args, "--output", "json"])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"aws {' '.join(args)} failed ({res.returncode}): {res.stderr.strip()}")
    return json.loads(res.stdout) if res.stdout.strip() else {}


def ensure_network(
    profile: str | None,
    region: str,
    cfg: dict[str, Any],
    tag_name: str,
    *,
    vpc_cidr: str = "10.251.0.0/24",
    subnet_cidr: str = "10.251.0.0/25",
) -> dict[str, str]:
    net = cfg.setdefault("aws_network", {})
    if net.get("vpc_id") and net.get("subnet_id") and net.get("sg_id"):
        # Verify VPC still exists
        try:
            vpcs = _aws(profile, region, ["ec2", "describe-vpcs", "--vpc-ids", net["vpc_id"]])
            if vpcs.get("Vpcs"):
                return {"vpc_id": net["vpc_id"], "subnet_id": net["subnet_id"], "sg_id": net["sg_id"]}
        except RuntimeError:
            pass

    # Check if a tagged devbox VPC already exists in this account/region
    existing = _aws(
        profile,
        region,
        ["ec2", "describe-vpcs", "--filters", f"Name=tag:Name,Values={tag_name}", "Name=tag:perf-workshop-devbox,Values=true"],
    ).get("Vpcs", [])
    if existing:
        vpc_id = existing[0]["VpcId"]
        subnets = _aws(profile, region, ["ec2", "describe-subnets", "--filters", f"Name=vpc-id,Values={vpc_id}"]).get("Subnets", [])
        sgs = _aws(
            profile,
            region,
            ["ec2", "describe-security-groups", "--filters", f"Name=vpc-id,Values={vpc_id}", f"Name=group-name,Values={tag_name}-sg"],
        ).get("SecurityGroups", [])
        if subnets and sgs:
            net.update({"vpc_id": vpc_id, "subnet_id": subnets[0]["SubnetId"], "sg_id": sgs[0]["GroupId"]})
            return {"vpc_id": vpc_id, "subnet_id": subnets[0]["SubnetId"], "sg_id": sgs[0]["GroupId"]}

    vpc = _aws(
        profile,
        region,
        [
            "ec2",
            "create-vpc",
            "--cidr-block",
            vpc_cidr,
            "--tag-specifications",
            f"ResourceType=vpc,Tags=[{{Key=Name,Value={tag_name}}},{{Key=perf-workshop-devbox,Value=true}}]",
        ],
    )["Vpc"]
    vpc_id = vpc["VpcId"]
    _aws(profile, region, ["ec2", "modify-vpc-attribute", "--vpc-id", vpc_id, "--enable-dns-support", "{\"Value\":true}"])
    _aws(profile, region, ["ec2", "modify-vpc-attribute", "--vpc-id", vpc_id, "--enable-dns-hostnames", "{\"Value\":true}"])

    igw_id = _aws(
        profile,
        region,
        [
            "ec2",
            "create-internet-gateway",
            "--tag-specifications",
            f"ResourceType=internet-gateway,Tags=[{{Key=Name,Value={tag_name}-igw}},{{Key=perf-workshop-devbox,Value=true}}]",
        ],
    )["InternetGateway"]["InternetGatewayId"]
    _aws(profile, region, ["ec2", "attach-internet-gateway", "--internet-gateway-id", igw_id, "--vpc-id", vpc_id])

    subnet_id = _aws(
        profile,
        region,
        [
            "ec2",
            "create-subnet",
            "--vpc-id",
            vpc_id,
            "--cidr-block",
            subnet_cidr,
            "--tag-specifications",
            f"ResourceType=subnet,Tags=[{{Key=Name,Value={tag_name}-pub}},{{Key=perf-workshop-devbox,Value=true}}]",
        ],
    )["Subnet"]["SubnetId"]
    _aws(profile, region, ["ec2", "modify-subnet-attribute", "--subnet-id", subnet_id, "--map-public-ip-on-launch"])

    rt_id = _aws(
        profile,
        region,
        [
            "ec2",
            "create-route-table",
            "--vpc-id",
            vpc_id,
            "--tag-specifications",
            f"ResourceType=route-table,Tags=[{{Key=Name,Value={tag_name}-rt}},{{Key=perf-workshop-devbox,Value=true}}]",
        ],
    )["RouteTable"]["RouteTableId"]
    _aws(profile, region, ["ec2", "create-route", "--route-table-id", rt_id, "--destination-cidr-block", "0.0.0.0/0", "--gateway-id", igw_id])
    _aws(profile, region, ["ec2", "associate-route-table", "--route-table-id", rt_id, "--subnet-id", subnet_id])

    sg_id = _aws(
        profile,
        region,
        [
            "ec2",
            "create-security-group",
            "--group-name",
            f"{tag_name}-sg",
            "--description",
            "Zero-inbound SSM-only perf workshop devbox security group",
            "--vpc-id",
            vpc_id,
        ],
    )["GroupId"]
    net.update({"vpc_id": vpc_id, "subnet_id": subnet_id, "sg_id": sg_id})
    return {"vpc_id": vpc_id, "subnet_id": subnet_id, "sg_id": sg_id}


def _build_user_data(ttl_minutes: int, shutdown_iso_utc: str) -> str:
    return f"""#!/bin/bash
set -euo pipefail
exec > /var/log/perf-devbox-bootstrap.log 2>&1

# Arm guaranteed auto-shutdown FIRST (InstanceInitiatedShutdownBehavior=terminate)
shutdown -P +{ttl_minutes} "perf-workshop devbox TTL reached ({shutdown_iso_utc})"
echo "Auto-shutdown armed for +{ttl_minutes}m ({shutdown_iso_utc})" > /var/log/perf-devbox-autoshutdown.log

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \\
  ca-certificates curl git jq zstd build-essential pkg-config \\
  postgresql postgresql-client python3 python3-venv python3-pip \\
  docker.io docker-buildx

systemctl enable --now docker
systemctl enable --now postgresql
sudo -u postgres psql -c "ALTER USER postgres WITH PASSWORD 'postgres';" || true

# Loopback-only trust auth on this single-tenant, zero-inbound ephemeral benchmark host.
PG_HBA=$(find /etc/postgresql -name pg_hba.conf | head -n 1)
if [ -n "$PG_HBA" ]; then
  sed -i '/^local\\s\\+all\\s\\+all\\s/s/peer/trust/; /^host\\s\\+all\\s\\+all\\s\\+127\\.0\\.0\\.1\\/32\\s/s/scram-sha-256\\|md5/trust/; /^host\\s\\+all\\s\\+all\\s\\+::1\\/128\\s/s/scram-sha-256\\|md5/trust/' "$PG_HBA"
  systemctl reload postgresql
fi

# Install uv (system-wide)
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh

# Install Go 1.24+ and vegeta for open-loop HTTP load generation
GO_VER="1.24.4"
curl -LsSf "https://go.dev/dl/go${{GO_VER}}.linux-amd64.tar.gz" | tar -C /usr/local -xzf -
ln -sf /usr/local/go/bin/go /usr/local/bin/go
ln -sf /usr/local/go/bin/gofmt /usr/local/bin/gofmt
GOPATH=/opt/go /usr/local/bin/go install github.com/tsenart/vegeta@latest || true
ln -sf /opt/go/bin/vegeta /usr/local/bin/vegeta || true

mkdir -p /work
chmod 1777 /work
touch /var/log/perf-devbox-ready
echo "DEVBOX_READY $(date -u +%Y-%m-%dT%H:%M:%SZ)"
"""


def cmd_launch(args: argparse.Namespace) -> int:
    cfg = _load_config(args.config)
    profile = args.profile or cfg.get("aws_profile")
    region = args.region or cfg.get("aws_region", "us-west-2")
    instance_type = args.instance_type or cfg.get("instance_type", "m6i.4xlarge")
    instance_profile = args.instance_profile or cfg.get("iam_instance_profile")
    if not instance_profile:
        raise SystemExit("ERROR: --instance-profile (or iam_instance_profile in local/runner-config.json) is required for SSM")
    ttl_hours = float(args.ttl_hours)
    ttl_minutes = max(30, int(round(ttl_hours * 60)))
    now_utc = dt.datetime.now(dt.timezone.utc)
    shutdown_utc = now_utc + dt.timedelta(minutes=ttl_minutes)
    shutdown_iso = shutdown_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    tag_name = args.name or cfg.get("devbox_name", "perf-workshop-devbox")
    vpc_cidr = args.vpc_cidr or cfg.get("vpc_cidr", "10.251.0.0/24")
    subnet_cidr = args.subnet_cidr or cfg.get("subnet_cidr", "10.251.0.0/25")

    net = ensure_network(profile, region, cfg, tag_name, vpc_cidr=vpc_cidr, subnet_cidr=subnet_cidr)
    ami_id = args.ami or _aws(
        profile,
        region,
        ["ssm", "get-parameter", "--name", "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"],
    )["Parameter"]["Value"]

    user_data = _build_user_data(ttl_minutes, shutdown_iso)
    user_data_b64 = base64.b64encode(user_data.encode("utf-8")).decode("ascii")

    tags = [
        f"{{Key=Name,Value={tag_name}}}",
        "{Key=perf-workshop-devbox,Value=true}",
        f"{{Key=AutoShutdownAtUTC,Value={shutdown_iso}}}",
    ]
    if args.owner:
        tags.append(f"{{Key=Owner,Value={args.owner}}}")

    run_args = [
        "ec2",
        "run-instances",
        "--image-id",
        ami_id,
        "--instance-type",
        instance_type,
        "--subnet-id",
        net["subnet_id"],
        "--security-group-ids",
        net["sg_id"],
        "--iam-instance-profile",
        f"Name={instance_profile}",
        "--instance-initiated-shutdown-behavior",
        "terminate",
        "--block-device-mappings",
        f'[{{"DeviceName":"/dev/sda1","Ebs":{{"VolumeSize":{args.volume_gb},"VolumeType":"gp3","DeleteOnTermination":true}}}}]',
        "--user-data",
        user_data_b64,
        "--tag-specifications",
        f"ResourceType=instance,Tags=[{','.join(tags)}]",
    ]
    res = _aws(profile, region, run_args, timeout=45)
    inst = res["Instances"][0]
    instance_id = inst["InstanceId"]

    cfg.update(
        {
            "backend": "aws-ssm-devbox",
            "aws_profile": profile,
            "aws_region": region,
            "iam_instance_profile": instance_profile,
            "devbox_name": tag_name,
            "instance_type": instance_type,
            "instance_id": instance_id,
            "ami_id": ami_id,
            "launched_at_utc": now_utc.isoformat(),
            "auto_shutdown_at_utc": shutdown_utc.isoformat(),
            "ttl_hours": ttl_hours,
        }
    )
    _save_config(args.config, cfg)
    print(
        json.dumps(
            {
                "instance_id": instance_id,
                "instance_type": instance_type,
                "region": region,
                "vpc_id": net["vpc_id"],
                "subnet_id": net["subnet_id"],
                "sg_id": net["sg_id"],
                "auto_shutdown_at_utc": shutdown_iso,
                "config_saved": str(args.config),
            },
            indent=2,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_config(args.config)
    profile = args.profile or cfg.get("aws_profile")
    region = args.region or cfg.get("aws_region", "us-west-2")
    instance_id = args.instance_id or cfg.get("instance_id")
    if not instance_id:
        print(json.dumps({"backend": cfg.get("backend", "local"), "instance_id": None, "state": "none"}, indent=2))
        return 0
    ec2 = _aws(profile, region, ["ec2", "describe-instances", "--instance-ids", instance_id])
    inst = ec2["Reservations"][0]["Instances"][0]
    ssm = _aws(
        profile,
        region,
        ["ssm", "describe-instance-information", "--filters", f"Key=InstanceIds,Values={instance_id}"],
    ).get("InstanceInformationList", [])
    ping = ssm[0]["PingStatus"] if ssm else "Offline"
    out = {
        "instance_id": instance_id,
        "instance_type": inst.get("InstanceType"),
        "state": inst["State"]["Name"],
        "ssm_ping": ping,
        "private_ip": inst.get("PrivateIpAddress"),
        "auto_shutdown_at_utc": cfg.get("auto_shutdown_at_utc"),
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_exec(args: argparse.Namespace) -> int:
    cfg = _load_config(args.config)
    profile = args.profile or cfg.get("aws_profile")
    region = args.region or cfg.get("aws_region", "us-west-2")
    instance_id = args.instance_id or cfg.get("instance_id")
    if not instance_id:
        raise SystemExit("ERROR: no active instance_id in config")

    params = json.dumps({"commands": [args.command]})
    send = _aws(
        profile,
        region,
        [
            "ssm",
            "send-command",
            "--instance-ids",
            instance_id,
            "--document-name",
            "AWS-RunShellScript",
            "--parameters",
            params,
            "--timeout-seconds",
            str(args.timeout),
        ],
        timeout=30,
    )
    cmd_id = send["Command"]["CommandId"]
    deadline = time.time() + args.timeout + 15
    while time.time() < deadline:
        time.sleep(2.0)
        try:
            inv = _aws(profile, region, ["ssm", "get-command-invocation", "--command-id", cmd_id, "--instance-id", instance_id])
        except RuntimeError:
            continue
        status = inv.get("Status")
        if status in {"Success", "Failed", "Cancelled", "TimedOut"}:
            if inv.get("StandardOutputContent"):
                sys.stdout.write(inv["StandardOutputContent"])
            if inv.get("StandardErrorContent"):
                sys.stderr.write(inv["StandardErrorContent"])
            return 0 if status == "Success" else int(inv.get("ResponseCode") or 1)
    raise SystemExit(f"ERROR: SSM command {cmd_id} timed out")


def cmd_push(args: argparse.Namespace) -> int:
    """Push a local file to the devbox over an ephemeral AWS SSM port-forwarding tunnel."""
    import hashlib
    import socket

    cfg = _load_config(args.config)
    profile = args.profile or cfg.get("aws_profile")
    region = args.region or cfg.get("aws_region", "us-west-2")
    instance_id = args.instance_id or cfg.get("instance_id")
    if not instance_id:
        raise SystemExit("ERROR: no active instance_id in config")

    src = Path(args.local_path).resolve()
    data = src.read_bytes()
    expected_sha = hashlib.sha256(data).hexdigest()
    remote_path = args.remote_path
    port = args.port

    py_code = (
        f"import hashlib, os, socket\n"
        f"os.makedirs(os.path.dirname({remote_path!r}) or '.', exist_ok=True)\n"
        f"s = socket.socket()\n"
        f"s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"s.bind(('127.0.0.1', {port}))\n"
        f"s.listen(1)\n"
        f"s.settimeout(90)\n"
        f"c, _ = s.accept()\n"
        f"c.settimeout(90)\n"
        f"buf = bytearray()\n"
        f"while len(buf) < {len(data)}:\n"
        f"    chunk = c.recv(min(262144, {len(data)} - len(buf)))\n"
        f"    if not chunk:\n"
        f"        raise RuntimeError(f'eof at {{len(buf)}}')\n"
        f"    buf.extend(chunk)\n"
        f"with open({remote_path!r}, 'wb') as fh:\n"
        f"    fh.write(buf)\n"
        f"digest = hashlib.sha256(buf).hexdigest()\n"
        f"c.sendall((digest + '\\n').encode())\n"
        f"c.close(); s.close()\n"
        f"assert digest == {expected_sha!r}\n"
    )
    py_b64 = base64.b64encode(py_code.encode("utf-8")).decode("ascii")
    recv_script = f"echo {py_b64} | base64 -d | python3"
    _aws(
        profile,
        region,
        [
            "ssm",
            "send-command",
            "--instance-ids",
            instance_id,
            "--document-name",
            "AWS-RunShellScript",
            "--parameters",
            json.dumps({"commands": [recv_script]}),
            "--timeout-seconds",
            "120",
        ],
        timeout=30,
    )
    time.sleep(3.0)

    tunnel_cmd = ["aws"]
    if profile:
        tunnel_cmd.extend(["--profile", profile])
    tunnel_cmd.extend(
        [
            "--region",
            region,
            "ssm",
            "start-session",
            "--target",
            instance_id,
            "--document-name",
            "AWS-StartPortForwardingSession",
            "--parameters",
            json.dumps({"portNumber": [str(port)], "localPortNumber": [str(port)]}),
        ]
    )
    tunnel = subprocess.Popen(tunnel_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.time() + 30.0
        sock = None
        while time.time() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
                break
            except OSError:
                time.sleep(0.5)
        if sock is None:
            raise RuntimeError("SSM port-forwarding tunnel did not come up in time")
        try:
            sock.settimeout(60.0)
            sock.sendall(data)
            reply = b""
            while not reply.endswith(b"\n"):
                chunk = sock.recv(1024)
                if not chunk:
                    break
                reply += chunk
            got_sha = reply.decode().strip()
            if got_sha != expected_sha:
                raise RuntimeError(f"SHA mismatch on remote: expected {expected_sha}, got {got_sha}")
        finally:
            sock.close()
    finally:
        tunnel.terminate()
        try:
            tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired:
            tunnel.kill()
            tunnel.wait(timeout=5)

    print(json.dumps({"pushed": str(src), "remote_path": remote_path, "bytes": len(data), "sha256": expected_sha}, indent=2))
    return 0


def cmd_terminate(args: argparse.Namespace) -> int:
    cfg = _load_config(args.config)
    profile = args.profile or cfg.get("aws_profile")
    region = args.region or cfg.get("aws_region", "us-west-2")
    instance_id = args.instance_id or cfg.get("instance_id")
    if not instance_id:
        print(json.dumps({"terminated": None, "note": "no active instance_id"}))
        return 0
    _aws(profile, region, ["ec2", "terminate-instances", "--instance-ids", instance_id])
    cfg["last_terminated_instance_id"] = instance_id
    cfg["instance_id"] = None
    cfg["backend"] = "local"
    _save_config(args.config, cfg)
    print(json.dumps({"terminated": instance_id, "config_updated": str(args.config)}, indent=2))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    p.add_argument("--profile", default=None)
    p.add_argument("--region", default=None)
    sub = p.add_subparsers(dest="subcmd", required=True)

    pl = sub.add_parser("launch", help="Launch an auto-terminating Linux x86_64 devbox")
    pl.add_argument("--instance-type", default=None)
    pl.add_argument("--instance-profile", default=None)
    pl.add_argument("--ttl-hours", type=float, default=12.0)
    pl.add_argument("--volume-gb", type=int, default=100)
    pl.add_argument("--name", default=None)
    pl.add_argument("--vpc-cidr", default=None)
    pl.add_argument("--subnet-cidr", default=None)
    pl.add_argument("--owner", default=None)
    pl.add_argument("--ami", default=None)

    ps = sub.add_parser("status", help="Show instance + SSM readiness")
    ps.add_argument("--instance-id", default=None)

    pe = sub.add_parser("exec", help="Execute a shell command over SSM")
    pe.add_argument("--instance-id", default=None)
    pe.add_argument("--timeout", type=int, default=120)
    pe.add_argument("command")

    pp = sub.add_parser("push", help="Push a local file to the devbox over SSM port-forwarding")
    pp.add_argument("--instance-id", default=None)
    pp.add_argument("--port", type=int, default=19999)
    pp.add_argument("local_path")
    pp.add_argument("remote_path")

    pt = sub.add_parser("terminate", help="Terminate the active devbox now")
    pt.add_argument("--instance-id", default=None)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.subcmd == "launch":
        return cmd_launch(args)
    if args.subcmd == "status":
        return cmd_status(args)
    if args.subcmd == "exec":
        return cmd_exec(args)
    if args.subcmd == "push":
        return cmd_push(args)
    if args.subcmd == "terminate":
        return cmd_terminate(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
