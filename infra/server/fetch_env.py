"""Helpers for deploy.sh that need AWS, through the instance role.

    python3 fetch_env.py <sha>          env file for docker compose, on stdout
    python3 fetch_env.py --ecr-password  password for `docker login`

Python and boto3 (Ubuntu's python3-boto3) instead of the AWS CLI: Ubuntu
24.04 has no AWS CLI v2 package. Standard library plus boto3 only.
"""

import base64
import re
import sys

import boto3

REGION = "ap-northeast-2"
PREFIX = "/igeo-cards/"
# What docker-compose.prod.yml needs. A missing one stops the deploy here
# rather than starting a container with an empty secret.
REQUIRED = {
    "ECR_REGISTRY",
    "S3_BUCKET",
    "POSTGRES_PASSWORD",
    "JWT_SECRET",
    "GEMINI_API_KEY",
    "REGISTRATION_INVITE_CODE",
}
# Compose reads env files line by line; a newline, quote or # in a value
# would be misread, so such a value is refused instead.
SAFE_VALUE = re.compile(r"[A-Za-z0-9._~:/@+=-]*")


def env_file(sha: str) -> str:
    ssm = boto3.client("ssm", region_name=REGION)
    values = {}
    for page in ssm.get_paginator("get_parameters_by_path").paginate(
        Path=PREFIX, WithDecryption=True
    ):
        for param in page["Parameters"]:
            name = param["Name"].removeprefix(PREFIX)
            if not SAFE_VALUE.fullmatch(param["Value"]):
                # The name only: never print a secret's value.
                sys.exit(f"parameter {name} has characters an env file can't hold")
            values[name] = param["Value"]
    missing = REQUIRED - values.keys()
    if missing:
        sys.exit(f"missing SSM parameters: {', '.join(sorted(missing))}")
    values["IMAGE_TAG"] = sha
    return "".join(f"{k}={v}\n" for k, v in sorted(values.items()))


def ecr_password() -> str:
    token = boto3.client("ecr", region_name=REGION).get_authorization_token()
    user_pass = base64.b64decode(token["authorizationData"][0]["authorizationToken"]).decode()
    return user_pass.removeprefix("AWS:")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if sys.argv[1] == "--ecr-password":
        print(ecr_password())
    else:
        print(env_file(sys.argv[1]), end="")
