#!/usr/bin/env bash
# Create or update the `ticklock` CloudFormation stack, explaining any failure in plain words.
#
# - A stack whose first creation failed sits in ROLLBACK_COMPLETE and can't be updated:
#   print why it failed, delete it, remove disks it left behind, then create it again.
# - The Availability Zone is chosen once (one that offers the instance type) and kept in
#   SSM, so a re-run never moves the server (moving it would replace the disk).
set -Eeuo pipefail
STACK=ticklock
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"

failures() {   # the stack's FAILED events, newest first
  aws cloudformation describe-stack-events --stack-name "$1" --max-items 80 \
    --query 'StackEvents[?contains(ResourceStatus, `FAILED`)].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]' \
    --output text 2>/dev/null | head -20 || true
}

explain() {    # print failures to the log and the run summary
  local f; f="$(failures "$1")"
  [ -n "$f" ] || f="(no failure events found)"
  echo "---- why AWS refused ----"; echo "$f"
  {
    echo "### AWS couldn't create the server"
    echo '```'; echo "$f"; echo '```'
    if grep -qi "must be verified" <<<"$f"; then
      echo "**Your AWS account needs verifying before it can use CloudFront.** Open a case at"
      echo "https://console.aws.amazon.com/support/home#/case/create (Account and billing → Account),"
      echo "paste the error above, and run **1 · Set up server** again once AWS confirms."
    elif grep -qiE "vcpu|PendingVerification|being validated|limit" <<<"$f"; then
      echo "**Your AWS account isn't allowed to start this server yet** (new accounts are often"
      echo "limited for a few hours). Wait for AWS's activation email, then run this again."
    fi
  } >> "$summary"
}

status="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)"
echo "Current stack status: $status"
case "$status" in
  ROLLBACK_COMPLETE|ROLLBACK_FAILED|DELETE_FAILED)
    echo "The last attempt to create the server failed and AWS rolled it back."
    explain "$STACK"
    created="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].CreationTime' --output text)"
    echo "Removing the failed stack (created $created) before trying again…"
    aws cloudformation delete-stack --stack-name "$STACK"
    if ! aws cloudformation wait stack-delete-complete --stack-name "$STACK"; then
      explain "$STACK"
      echo "::error::AWS couldn't remove the failed stack. The reason is printed above."; exit 1
    fi
    # The root disk keeps DeleteOnTermination=false (protects data), so a rolled-back first
    # creation leaves an unattached disk. Only disks created by that failed attempt are
    # removed: the stack never finished, so nothing was ever installed on them.
    vols="$(aws ec2 describe-volumes --filters Name=status,Values=available Name=tag:ticklock:backup,Values=daily \
            --query "Volumes[?CreateTime>='$created'].VolumeId" --output text)"
    for v in $vols; do echo "Deleting disk left by the failed attempt: $v"; aws ec2 delete-volume --volume-id "$v"; done
    ;;
  *_IN_PROGRESS)
    echo "Another change to the server is still running ($status); waiting for it to finish…"
    for _ in $(seq 1 120); do
      sleep 30
      status="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text)"
      [[ "$status" == *_IN_PROGRESS ]] || break
    done
    echo "Now: $status"
    ;;
esac

# Availability Zone: reuse the stored one; otherwise the first AZ offering the instance type.
az="$(aws ssm get-parameter --name /ticklock/config/AVAILABILITY_ZONE --query Parameter.Value --output text 2>/dev/null || true)"
if [ -z "$az" ] || [ "$az" = "None" ]; then
  az="$(aws ec2 describe-instance-type-offerings --location-type availability-zone \
        --filters "Name=instance-type,Values=$INSTANCE_TYPE" --query 'InstanceTypeOfferings[].Location' --output text \
        | tr '\t' '\n' | sort | head -1)"
  [ -n "$az" ] || { echo "::error::No Availability Zone in $AWS_REGION offers $INSTANCE_TYPE."; exit 1; }
  aws ssm put-parameter --name /ticklock/config/AVAILABILITY_ZONE --type String --value "$az" --overwrite >/dev/null
fi
echo "Availability Zone: $az"

pl="$(aws ec2 describe-managed-prefix-lists --filters Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing \
      --query 'PrefixLists[0].PrefixListId' --output text)"
origin="$(aws ssm get-parameter --name /ticklock/generated/ORIGIN_SECRET_CLOUDFRONT --with-decryption --query Parameter.Value --output text)"
echo "::add-mask::$origin"

if ! aws cloudformation deploy --stack-name "$STACK" --template-file "$here/../aws/ticklock.yaml" \
      --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
      --parameter-overrides "InstanceType=$INSTANCE_TYPE" "DiskGb=$DISK_GB" "CloudFrontPrefixList=$pl" \
                            "OriginSecret=$origin" "AvailabilityZone=$az" \
      --tags Project=TickLock; then
  explain "$STACK"
  echo "::error::CloudFormation couldn't create or update the server. The reason is printed above and on the run summary."
  exit 1
fi

out="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].Outputs' --output json)"
get() { echo "$out" | jq -r --arg k "$1" '.[] | select(.OutputKey==$k) | .OutputValue'; }
iid="$(get InstanceId)"; cfd="$(get CloudFrontDomain)"; ip="$(get PublicIp)"
aws ssm put-parameter --name /ticklock/config/API_ORIGIN --type String --value "https://$cfd" --overwrite >/dev/null
aws ssm put-parameter --name /ticklock/config/INSTANCE_ID --type String --value "$iid" --overwrite >/dev/null
{ echo "INSTANCE_ID=$iid"; echo "CLOUDFRONT=$cfd"; echo "SERVER_IP=$ip"; } >> "${GITHUB_ENV:-/dev/null}"
echo "Server $iid at $ip; CloudFront https://$cfd"
