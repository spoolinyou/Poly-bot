#!/usr/bin/env bash
# Create or update the `ticklock` CloudFormation stack, explaining any failure in plain words.
#
# - A stack whose first creation failed sits in ROLLBACK_COMPLETE and can't be updated:
#   print why it failed, delete it, remove disks it left behind, then create it again.
# - AWS's Free plan only allows free-tier-eligible instance sizes. When AWS refuses the
#   preferred size for that reason, the account is remembered as on the Free plan
#   (SSM /ticklock/config/AWS_PLAN=free) and FREE_PLAN_INSTANCE_TYPE is used instead.
#   After upgrading the AWS account, run the button with aws_plan=paid to switch back.
# - The Availability Zone is chosen once (one that offers the instance type) and kept in
#   SSM, so a re-run never moves the server (moving it would replace the disk).
#
# Inputs (env): AWS_REGION INSTANCE_TYPE FREE_PLAN_INSTANCE_TYPE DISK_GB, optional AWS_PLAN_OVERRIDE=paid|free
set -Eeuo pipefail
STACK=ticklock
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
summary="${GITHUB_STEP_SUMMARY:-/dev/null}"
FREE_PLAN_INSTANCE_TYPE="${FREE_PLAN_INSTANCE_TYPE:-c7i-flex.large}"

ssm_get() { aws ssm get-parameter --name "$1" --query Parameter.Value --output text 2>/dev/null || true; }
ssm_put() { aws ssm put-parameter --name "$1" --type String --value "$2" --overwrite >/dev/null; }
stack_status() { aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE; }

failures() {   # the stack's FAILED events, newest first
  aws cloudformation describe-stack-events --stack-name "$STACK" --max-items 80 \
    --query 'StackEvents[?contains(ResourceStatus, `FAILED`)].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]' \
    --output text 2>/dev/null | grep -v '^None$' | head -20 || true
}

LAST_FAILURE=""
explain() {    # print the latest failures to the log and the run summary
  LAST_FAILURE="$(failures)"
  [ -n "$LAST_FAILURE" ] || LAST_FAILURE="(no failure events found)"
  echo "---- why AWS refused ----"; echo "$LAST_FAILURE"
  {
    echo "### AWS couldn't create or update the server"
    echo '```'; echo "$LAST_FAILURE"; echo '```'
    if grep -qi "not eligible for Free Tier" <<<"$LAST_FAILURE"; then
      echo "Your AWS account is on AWS's **Free plan**, which only allows free-tier-eligible server sizes."
      echo "PolyCracker switches to \`$FREE_PLAN_INSTANCE_TYPE\` (2 vCPU / 4 GB), paid from your AWS credits."
    elif grep -qi "must be verified" <<<"$LAST_FAILURE"; then
      echo "**Your AWS account needs verifying before it can use CloudFront.** Open a case at"
      echo "https://console.aws.amazon.com/support/home#/case/create (Account and billing → Account),"
      echo "paste the error above, and run **1 · Set up server** again once AWS confirms."
    elif grep -qiE "vcpu|PendingVerification|being validated|limit" <<<"$LAST_FAILURE"; then
      echo "**Your AWS account isn't allowed to start this server yet** (new accounts are often"
      echo "limited for a few hours). Wait for AWS's activation email, then run this again."
    fi
  } >> "$summary"
}

cleanup_failed_create() {
  # Only for a stack whose *first creation* failed (ROLLBACK_COMPLETE etc.): nothing was
  # ever installed on it, so it and the disks it created can go.
  local created vols
  created="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].CreationTime' --output text)"
  echo "Removing the failed stack (created $created) before trying again…"
  aws cloudformation delete-stack --stack-name "$STACK"
  if ! aws cloudformation wait stack-delete-complete --stack-name "$STACK"; then
    explain
    echo "::error::AWS couldn't remove the failed stack. The reason is printed above."; exit 1
  fi
  # The root disk keeps DeleteOnTermination=false (protects data), so a rolled-back first
  # creation can leave an unattached disk. Only disks created during that attempt are removed.
  vols="$(aws ec2 describe-volumes --filters Name=status,Values=available Name=tag:ticklock:backup,Values=daily \
          --query "Volumes[?CreateTime>='$created'].VolumeId" --output text)"
  for v in $vols; do echo "Deleting disk left by the failed attempt: $v"; aws ec2 delete-volume --volume-id "$v"; done
}

settle_previous() {
  local status; status="$(stack_status)"
  echo "Current stack status: $status"
  case "$status" in
    *_IN_PROGRESS)
      echo "Another change to the server is still running; waiting for it to finish…"
      for _ in $(seq 1 120); do
        sleep 30
        status="$(stack_status)"
        [[ "$status" == *_IN_PROGRESS ]] || break
      done
      echo "Now: $status"
      ;;
  esac
  case "$status" in
    # Only these mean the stack's FIRST creation failed (an update failure is UPDATE_ROLLBACK_*),
    # so no server ever ran on it and it is safe to remove with its disks.
    ROLLBACK_COMPLETE|ROLLBACK_FAILED|CREATE_FAILED)
      echo "The last attempt to create the server failed and AWS rolled it back."
      explain
      grep -qi "not eligible for Free Tier" <<<"$LAST_FAILURE" && ssm_put /ticklock/config/AWS_PLAN free
      cleanup_failed_create
      ;;
    DELETE_FAILED|UPDATE_ROLLBACK_FAILED)
      # A server that existed: never delete it or its disk automatically.
      explain
      echo "::error::The server's stack is in $status. It may hold data, so PolyCracker won't touch it automatically. Use 'Ask Claude' on this run."
      exit 1
      ;;
  esac
}

choose_az() {  # $1 = instance type → prints the AZ to use
  local offered stored current
  offered="$(aws ec2 describe-instance-type-offerings --location-type availability-zone \
             --filters "Name=instance-type,Values=$1" --query 'InstanceTypeOfferings[].Location' --output text | tr '\t' '\n' | sort)"
  [ -n "$offered" ] || { echo "::error::No Availability Zone in $AWS_REGION offers $1." >&2; return 1; }
  if [ "$(stack_status)" != NONE ]; then
    current="$(aws cloudformation describe-stacks --stack-name "$STACK" \
               --query "Stacks[0].Parameters[?ParameterKey=='AvailabilityZone'].ParameterValue" --output text)"
    if [ -n "$current" ] && [ "$current" != None ]; then
      grep -qx "$current" <<<"$offered" || { echo "::error::The server lives in $current, which doesn't offer $1. Choose another INSTANCE_TYPE." >&2; return 1; }
      echo "$current"; return 0
    fi
  fi
  stored="$(ssm_get /ticklock/config/AVAILABILITY_ZONE)"
  if [ -n "$stored" ] && [ "$stored" != None ] && grep -qx "$stored" <<<"$offered"; then echo "$stored"; return 0; fi
  stored="$(head -1 <<<"$offered")"
  ssm_put /ticklock/config/AVAILABILITY_ZONE "$stored"
  echo "$stored"
}

deploy() {     # $1 = instance type
  local az pl origin
  # (errexit is off inside `if ! deploy`, so every step checks its own result)
  az="$(choose_az "$1")" || return 1
  echo "Instance type $1 in $az"
  pl="$(aws ec2 describe-managed-prefix-lists --filters Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing \
        --query 'PrefixLists[0].PrefixListId' --output text)" || return 1
  origin="$(aws ssm get-parameter --name /ticklock/generated/ORIGIN_SECRET_CLOUDFRONT --with-decryption --query Parameter.Value --output text)" || return 1
  echo "::add-mask::$origin"
  aws cloudformation deploy --stack-name "$STACK" --template-file "$here/../aws/ticklock.yaml" \
    --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
    --parameter-overrides "InstanceType=$1" "DiskGb=$DISK_GB" "CloudFrontPrefixList=$pl" \
                          "OriginSecret=$origin" "AvailabilityZone=$az" \
    --tags Project=TickLock
}

# ---------------------------------------------------------------- main
case "${AWS_PLAN_OVERRIDE:-}" in
  paid|free) ssm_put /ticklock/config/AWS_PLAN "$AWS_PLAN_OVERRIDE"; echo "AWS plan set to: $AWS_PLAN_OVERRIDE" ;;
esac
settle_previous

plan="$(ssm_get /ticklock/config/AWS_PLAN)"
itype="$INSTANCE_TYPE"
[ "$plan" = free ] && itype="$FREE_PLAN_INSTANCE_TYPE"
echo "AWS plan: ${plan:-unknown} → instance type $itype"

if ! deploy "$itype"; then
  explain
  if grep -qi "not eligible for Free Tier" <<<"$LAST_FAILURE" && [ "$itype" != "$FREE_PLAN_INSTANCE_TYPE" ]; then
    echo "AWS's Free plan refused $itype; retrying with $FREE_PLAN_INSTANCE_TYPE…"
    ssm_put /ticklock/config/AWS_PLAN free
    itype="$FREE_PLAN_INSTANCE_TYPE"
    settle_previous            # a failed first creation must be removed before retrying
    deploy "$itype" || { explain; echo "::error::CloudFormation couldn't create the server. The reason is printed above and on the run summary."; exit 1; }
  else
    echo "::error::CloudFormation couldn't create or update the server. The reason is printed above and on the run summary."
    exit 1
  fi
fi

out="$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].Outputs' --output json)"
get() { echo "$out" | jq -r --arg k "$1" '.[] | select(.OutputKey==$k) | .OutputValue'; }
iid="$(get InstanceId)"; cfd="$(get CloudFrontDomain)"; ip="$(get PublicIp)"
ssm_put /ticklock/config/API_ORIGIN "https://$cfd"
ssm_put /ticklock/config/INSTANCE_ID "$iid"
{ echo "INSTANCE_ID=$iid"; echo "CLOUDFRONT=$cfd"; echo "SERVER_IP=$ip"; echo "INSTANCE_TYPE_USED=$itype"; } >> "${GITHUB_ENV:-/dev/null}"
echo "Server $iid ($itype) at $ip; CloudFront https://$cfd"
