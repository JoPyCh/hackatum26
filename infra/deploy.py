"""Provision flagloop in the hackathon AWS account with boto3 (PROJECT.md §5.1).

CloudFormation/SAM is not allowed in the account, so this script creates or updates
every resource itself. Running it again is safe.

    uv run python infra/deploy.py               # everything
    uv run python infra/deploy.py --code-only   # rebuild the Lambda zip and update the functions

Before the first run, store the secrets once:
    aws ssm put-parameter --type SecureString --name /flagloop/flag_secret --value "$(openssl rand -hex 32)"
    aws ssm put-parameter --type SecureString --name /flagloop/launch_secret --value "$(openssl rand -hex 32)"

Account rules: IAM role names must not start with "hackatum"; S3 needs a LocationConstraint.
UNVALIDATED SAMPLE: run it once and fix what breaks.
"""

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# Tested: resource names without a team prefix work in this AWS account
# (a temporary Lambda named flagloop-prefix-probe was created, invoked and deleted).
PREFIX = "flagloop"
REGION = os.environ.get("AWS_REGION", "eu-central-1")
ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
RUNTIME = "python3.14"  # verified 2026-11-28: available in eu-central-1 (existing smoke Lambda runs on it)
INSTANCE_TYPE = "t3.large"
AMI_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
LAMBDA_RUNTIME_PROVIDED = {"boto3", "botocore", "s3transfer", "jmespath"}  # already in the Lambda runtime
NEVER_SHIP = {".git", ".venv", ".build", ".env", "TRACK.md", "runs", "__pycache__", ".pytest_cache"}

FUNCTIONS = {
    "portal": {"handler": "flagloop.portal.handler.handler", "timeout": 30},
    "generator": {"handler": "flagloop.generator.handler.handler", "timeout": 600},
    "grader": {"handler": "flagloop.grader.handler.handler", "timeout": 120, "concurrency": 5},
    "daily": {"handler": "flagloop.adapter.handler.handler", "timeout": 300},
}

session = boto3.Session(region_name=REGION)
sts, s3, ddb, sqs = (session.client(n) for n in ("sts", "s3", "dynamodb", "sqs"))
iam, lam, scheduler, ec2, ssm = (session.client(n) for n in ("iam", "lambda", "scheduler", "ec2", "ssm"))


# --- data ---------------------------------------------------------------------------------


def ensure_bucket(account: str) -> str:
    name = f"{PREFIX}-{account}-{REGION}"
    try:
        s3.create_bucket(Bucket=name, CreateBucketConfiguration={"LocationConstraint": REGION})
    except s3.exceptions.BucketAlreadyOwnedByYou:
        pass
    s3.put_public_access_block(Bucket=name, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
    })
    return name


def ensure_table() -> str:
    name = f"{PREFIX}-state"
    try:
        ddb.create_table(
            TableName=name, BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        )
    except ddb.exceptions.ResourceInUseException:
        pass
    ddb.get_waiter("table_exists").wait(TableName=name)
    return name


def ensure_queue() -> tuple[str, str]:
    dlq_url = sqs.create_queue(QueueName=f"{PREFIX}-jobs-dlq")["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    attrs = {"VisibilityTimeout": "900",
             "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"})}
    try:
        url = sqs.create_queue(QueueName=f"{PREFIX}-jobs", Attributes=attrs)["QueueUrl"]
    except sqs.exceptions.QueueNameExists:  # exists with other attributes
        url = sqs.get_queue_url(QueueName=f"{PREFIX}-jobs")["QueueUrl"]
        sqs.set_queue_attributes(QueueUrl=url, Attributes=attrs)
    arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    return url, arn


# --- IAM ----------------------------------------------------------------------------------


def ensure_role(name: str, service: str, policy: dict, managed: list[str] = ()) -> str:
    trust = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}]}
    try:
        arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
        time.sleep(10)  # IAM is eventually consistent; new roles can't be assumed right away
    except iam.exceptions.EntityAlreadyExistsException:
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(trust))
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
    iam.put_role_policy(RoleName=name, PolicyName=f"{name}-inline", PolicyDocument=json.dumps(policy))
    for policy_arn in managed:
        iam.attach_role_policy(RoleName=name, PolicyArn=policy_arn)
    return arn


def statement(actions: list[str], resources: list[str] | str) -> dict:
    return {"Effect": "Allow", "Action": actions, "Resource": resources}


def app_statements(account: str, bucket: str, table: str, queue_arn: str) -> list[dict]:
    return [
        statement(["s3:GetObject", "s3:PutObject", "s3:ListBucket"], [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"]),
        statement(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:DeleteItem"],
                  f"arn:aws:dynamodb:{REGION}:{account}:table/{table}"),
        statement(["ssm:GetParameter"], f"arn:aws:ssm:{REGION}:{account}:parameter/flagloop/*"),
        statement(["bedrock:InvokeModel"], "*"),  # Converse is authorized by InvokeModel
        statement(["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility"], queue_arn),
        statement(["lambda:InvokeFunction"], f"arn:aws:lambda:{REGION}:{account}:function:{PREFIX}-*"),
    ]


# --- Lambda -------------------------------------------------------------------------------


def build_lambda_zip() -> bytes:
    """flagloop/ + dependencies for Linux x86_64. boto3 comes with the Lambda runtime."""
    pkg = BUILD / "lambda"
    shutil.rmtree(pkg, ignore_errors=True)
    pkg.mkdir(parents=True)
    reqs = subprocess.run(["uv", "export", "--no-dev", "--no-hashes", "--no-emit-project"],
                          cwd=ROOT, check=True, capture_output=True, text=True).stdout
    keep = [line for line in reqs.splitlines()
            if line.strip() and not line.startswith(("#", " ")) and line.split("==")[0] not in LAMBDA_RUNTIME_PROVIDED]
    (BUILD / "requirements.txt").write_text("\n".join(keep) + "\n")
    subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(pkg), "--python-platform", "x86_64-manylinux2014",
                    "--python-version", RUNTIME.removeprefix("python"), "--only-binary", ":all:",
                    "-r", str(BUILD / "requirements.txt")], cwd=ROOT, check=True)
    shutil.copytree(ROOT / "flagloop", pkg / "flagloop", ignore=shutil.ignore_patterns("__pycache__"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(pkg.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(pkg))
    return buf.getvalue()


def ensure_function(name: str, spec: dict, role_arn: str, env: dict, bucket: str, key: str) -> str:
    fn = f"{PREFIX}-{name}"
    config = dict(FunctionName=fn, Role=role_arn, Handler=spec["handler"], Runtime=RUNTIME,
                  Timeout=spec["timeout"], MemorySize=512, Environment={"Variables": env})
    try:
        lam.get_function_configuration(FunctionName=fn)
        lam.update_function_code(FunctionName=fn, S3Bucket=bucket, S3Key=key)
        lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
        lam.update_function_configuration(**config)
        lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
    except lam.exceptions.ResourceNotFoundException:
        for attempt in range(6):  # the new role may not be assumable yet
            try:
                lam.create_function(**config, Code={"S3Bucket": bucket, "S3Key": key}, Architectures=["x86_64"])
                break
            except lam.exceptions.InvalidParameterValueException:
                if attempt == 5:
                    raise
                time.sleep(10)
        lam.get_waiter("function_active_v2").wait(FunctionName=fn)
    if "concurrency" in spec:
        try:
            lam.put_function_concurrency(FunctionName=fn, ReservedConcurrentExecutions=spec["concurrency"])
        except lam.exceptions.InvalidParameterValueException as err:  # small accounts can't reserve concurrency
            print(f"warning: no reserved concurrency for {fn}: {err}")
    return lam.get_function_configuration(FunctionName=fn)["FunctionArn"]


def ensure_function_url(name: str) -> str:
    fn = f"{PREFIX}-{name}"
    try:
        url = lam.get_function_url_config(FunctionName=fn)["FunctionUrl"]
    except lam.exceptions.ResourceNotFoundException:
        url = lam.create_function_url_config(FunctionName=fn, AuthType="NONE")["FunctionUrl"]
    # Public URLs need both statements (InvokeFunctionUrl + InvokeFunction restricted to URL calls);
    # with only the first one, newer accounts answer 403 Forbidden.
    permissions = [
        dict(StatementId="public-url", Action="lambda:InvokeFunctionUrl", FunctionUrlAuthType="NONE"),
        dict(StatementId="public-url-invoke", Action="lambda:InvokeFunction", InvokedViaFunctionUrl=True),
    ]
    for permission in permissions:
        try:
            lam.add_permission(FunctionName=fn, Principal="*", **permission)
        except lam.exceptions.ResourceConflictException:
            pass
    return url


def ensure_daily_schedule(daily_arn: str, account: str) -> None:
    role_arn = ensure_role(f"{PREFIX}-scheduler", "scheduler.amazonaws.com",
                           {"Version": "2012-10-17", "Statement": [statement(["lambda:InvokeFunction"], daily_arn)]})
    args = dict(Name=f"{PREFIX}-daily", ScheduleExpression="cron(0 2 * * ? *)",  # 02:00, off the demo/pitch hours
                ScheduleExpressionTimezone="Europe/Berlin", FlexibleTimeWindow={"Mode": "OFF"},
                Target={"Arn": daily_arn, "RoleArn": role_arn, "Input": "{}"})
    try:
        scheduler.create_schedule(**args)
    except scheduler.exceptions.ConflictException:
        scheduler.update_schedule(**args)


# --- EC2 challenge host -------------------------------------------------------------------


def tagged(name: str) -> list[dict]:
    return [{"Key": "Name", "Value": name}]


def ensure_eip() -> tuple[str, str]:
    found = ec2.describe_addresses(Filters=[{"Name": "tag:Name", "Values": [f"{PREFIX}-host"]}])["Addresses"]
    if found:
        return found[0]["PublicIp"], found[0]["AllocationId"]
    eip = ec2.allocate_address(Domain="vpc", TagSpecifications=[
        {"ResourceType": "elastic-ip", "Tags": tagged(f"{PREFIX}-host")}])
    return eip["PublicIp"], eip["AllocationId"]


def ensure_security_group() -> str:
    found = ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [f"{PREFIX}-host"]}])["SecurityGroups"]
    if found:
        return found[0]["GroupId"]
    group_id = ec2.create_security_group(GroupName=f"{PREFIX}-host", Description="flagloop challenge host, HTTP(S) only")["GroupId"]
    ec2.authorize_security_group_ingress(GroupId=group_id, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]} for port in (80, 443)])
    return group_id


def ensure_instance_profile(role_name: str) -> str:
    try:
        iam.create_instance_profile(InstanceProfileName=role_name)
    except iam.exceptions.EntityAlreadyExistsException:
        pass
    try:
        iam.add_role_to_instance_profile(InstanceProfileName=role_name, RoleName=role_name)
        time.sleep(10)  # instance profiles take a moment before run_instances accepts them
    except iam.exceptions.LimitExceededException:  # role already attached
        pass
    return role_name


def ensure_host(profile: str, group_id: str, user_data: str, allocation_id: str) -> str:
    found = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": [f"{PREFIX}-host"]},
                                            {"Name": "instance-state-name", "Values": ["pending", "running"]}])
    instances = [i for r in found["Reservations"] for i in r["Instances"]]
    if instances:
        instance_id = instances[0]["InstanceId"]
    else:
        ami = ssm.get_parameter(Name=AMI_PARAM)["Parameter"]["Value"]
        for attempt in range(6):
            try:
                instance_id = ec2.run_instances(
                    ImageId=ami, InstanceType=INSTANCE_TYPE, MinCount=1, MaxCount=1,
                    IamInstanceProfile={"Name": profile}, SecurityGroupIds=[group_id], UserData=user_data,
                    MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1, "HttpEndpoint": "enabled"},
                    BlockDeviceMappings=[{"DeviceName": "/dev/xvda", "Ebs": {"VolumeSize": 30, "VolumeType": "gp3"}}],
                    TagSpecifications=[{"ResourceType": "instance", "Tags": tagged(f"{PREFIX}-host")}],
                )["Instances"][0]["InstanceId"]
                break
            except ClientError as err:  # "Invalid IAM Instance Profile name" right after creating it
                if "InstanceProfile" not in str(err) or attempt == 5:
                    raise
                time.sleep(10)
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    ec2.associate_address(AllocationId=allocation_id, InstanceId=instance_id, AllowReassociation=True)
    return instance_id


def upload_code_and_bootstrap(bucket: str) -> None:
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if set(Path(info.name).parts) & NEVER_SHIP else info

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(ROOT, arcname=".", filter=keep)
    s3.put_object(Bucket=bucket, Key="deploy/flagloop.tar.gz", Body=buf.getvalue())
    s3.upload_file(str(ROOT / "infra" / "ec2" / "bootstrap.sh"), bucket, "deploy/bootstrap.sh")


# --- main ---------------------------------------------------------------------------------


def deploy(code_only: bool) -> dict:
    account = sts.get_caller_identity()["Account"]
    bucket, table = ensure_bucket(account), ensure_table()
    queue_url, queue_arn = ensure_queue()
    ip, allocation_id = ensure_eip()
    domain = f"{ip}.nip.io"

    policy = {"Version": "2012-10-17", "Statement": app_statements(account, bucket, table, queue_arn)}
    lambda_role = ensure_role(f"{PREFIX}-lambda", "lambda.amazonaws.com", policy,
                              ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"])
    s3.put_object(Bucket=bucket, Key="deploy/lambda.zip", Body=build_lambda_zip())
    env = {"FLAGLOOP_STORE": f"s3://{bucket}", "FLAGLOOP_TABLE": table, "FLAGLOOP_QUEUE_URL": queue_url,
           "FLAGLOOP_CHALLENGE_DOMAIN": domain, "FLAGLOOP_GENERATOR_FUNCTION": f"{PREFIX}-generator",
           "FLAGLOOP_GRADER_FUNCTION": f"{PREFIX}-grader", "FLAGLOOP_DAILY_FUNCTION": f"{PREFIX}-daily"}
    arns = {name: ensure_function(name, spec, lambda_role, env, bucket, "deploy/lambda.zip")
            for name, spec in FUNCTIONS.items()}
    portal_url = ensure_function_url("portal")
    if code_only:
        return {"portal": portal_url}

    ensure_daily_schedule(arns["daily"], account)
    upload_code_and_bootstrap(bucket)
    host_role = f"{PREFIX}-host"
    ensure_role(host_role, "ec2.amazonaws.com", policy, ["arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"])
    user_data = (
        "#!/bin/bash\n"
        f"until aws s3 cp s3://{bucket}/deploy/bootstrap.sh /root/bootstrap.sh; do sleep 15; done\n"
        f"bash /root/bootstrap.sh {bucket} {queue_url} {REGION} {domain} {table} {PREFIX}-generator\n"
    )
    instance_id = ensure_host(ensure_instance_profile(host_role), ensure_security_group(), user_data, allocation_id)
    return {"portal": portal_url, "challenge_domain": domain, "instance": instance_id, "bucket": bucket,
            "queue": queue_url}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--code-only", action="store_true", help="only rebuild and update the Lambda code")
    args = parser.parse_args()
    try:
        print(json.dumps(deploy(args.code_only), indent=2))
        return 0
    except ClientError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
