"""Sends the server's uptime, disk, memory, swap and certificate numbers to
CloudWatch.

EC2 reports CPU but can't see inside the machine, so disk and memory need a
reporter on the box. This script, run every 5 minutes by a systemd timer
(igeo-cards-metrics.timer, installed by bootstrap.sh), replaces the
CloudWatch agent: the agent is a separate download and a resident daemon
using memory on a box where memory is the scarce thing; this is a short-lived
process using the boto3 deploy.sh already needs. The alarms are in
infra/terraform/monitoring.tf.

The uptime check requests the site's public URL from the box itself. The
request leaves through the internet gateway and comes back in through the
Elastic IP, so it covers DNS, the security group, Nginx, TLS, the API and its
database. It replaces a Route 53 health check, whose alarm would have to live
in us-east-1, where the organization's region policy blocks CloudWatch alarms
and SNS. What it can't see is a problem only visible from outside AWS; a dead
box sends nothing, and the alarms treat missing data as an alarm.

The certificate number warns weeks ahead; the uptime check only fails once
the certificate has actually expired.
"""

import datetime as dt
import json
import os
import socket
import ssl
import sys
import time
import urllib.request

# Must match monitoring.tf, and the IAM condition in iam.tf.
NAMESPACE = "IgeoCards"


def memory_percents(meminfo: str) -> tuple[float, float]:
    """(memory used %, swap used %) from /proc/meminfo."""
    kib = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        kib[name] = int(rest.split()[0])
    # MemAvailable, not MemFree: the kernel can drop the page cache to make
    # room, so free memory alone would make the box look nearly full.
    memory = 100 * (kib["MemTotal"] - kib["MemAvailable"]) / kib["MemTotal"]
    swap_total = kib.get("SwapTotal", 0)
    swap = 100 * (swap_total - kib.get("SwapFree", 0)) / swap_total if swap_total else 0.0
    return memory, swap


def disk_percent(st: os.statvfs_result) -> float:
    """Used % of a filesystem, the way df computes it: the blocks reserved
    for root don't count as available."""
    used = st.f_blocks - st.f_bfree
    return 100 * used / (used + st.f_bavail)


def cert_days_left(host: str, now: dt.datetime, port: int = 443) -> float:
    """Days until the certificate Nginx serves for host expires. Connects to
    this box itself, so it checks what is actually served, not the file."""
    context = ssl.create_default_context()
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        with context.wrap_socket(sock, server_hostname=host) as tls:
            not_after = tls.getpeercert()["notAfter"]
    expires = dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), dt.UTC)
    return (expires - now).total_seconds() / 86400


def site_up(url: str, attempts: int = 3, wait: float = 20) -> bool:
    """True if url answers 200 with {"status": "ok"} within a few tries.
    Retrying for about a minute rides out the API restart during a deploy."""
    for attempt in range(attempts):
        try:
            # Verifies the certificate (urllib's default context).
            with urllib.request.urlopen(url, timeout=10) as resp:
                if resp.status == 200 and json.load(resp).get("status") == "ok":
                    return True
        except (OSError, ValueError) as exc:  # URLError, timeouts, bad JSON
            print(f"site check failed: {exc}", file=sys.stderr)
        if attempt < attempts - 1:
            time.sleep(wait)
    return False


def collect(domain: str) -> list[dict]:
    with open("/proc/meminfo") as f:
        memory, swap = memory_percents(f.read())
    disk = disk_percent(os.statvfs("/"))
    up = site_up(f"https://{domain}/health")
    data = [
        {"MetricName": "SiteUp", "Value": 1.0 if up else 0.0, "Unit": "None"},
        {"MetricName": "MemoryUsedPercent", "Value": memory, "Unit": "Percent"},
        {"MetricName": "SwapUsedPercent", "Value": swap, "Unit": "Percent"},
        {"MetricName": "DiskUsedPercent", "Value": disk, "Unit": "Percent"},
    ]
    try:
        days = cert_days_left(domain, dt.datetime.now(dt.UTC))
    except (OSError, ssl.SSLError) as exc:
        # An expired or unreadable certificate sends no value; the alarm
        # treats missing data as breaching, so it still alerts.
        print(f"certificate check failed: {exc}", file=sys.stderr)
    else:
        data.append({"MetricName": "CertDaysLeft", "Value": days, "Unit": "None"})
    return data


def main() -> None:
    import boto3  # Ubuntu's python3-boto3 on the server (bootstrap.sh)

    data = collect(os.environ["IGEO_DOMAIN"])
    boto3.client("cloudwatch").put_metric_data(Namespace=NAMESPACE, MetricData=data)


if __name__ == "__main__":
    main()
