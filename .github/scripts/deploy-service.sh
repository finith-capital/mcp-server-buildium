#!/usr/bin/env bash
# deploy-service.sh: point one Finith MCP platform service at an image tag and restart it; roll back on failure.
#
# Run by .github/workflows/deploy.yml with AWS credentials from GitHub OIDC (role finith-mcp-github-deploy).
# The same file lives in finith-mcp-platform, mcp-server-buildium and google-mcp; keep the copies equal.
#
# Env: SERVICE (api|buildium|google), ECR_REPO, TAG_PARAM, ASG (auto scaling group name), TAG (optional,
#      default: this commit), GITHUB_SHA, GITHUB_ACTOR
set -euo pipefail

DOC=finith-mcp-restart-service
TAG="${TAG:-${GITHUB_SHA::7}}"
[[ "$TAG" =~ ^[0-9a-f]{7,40}$ ]] || { echo "::error::tag must be a commit id, got '$TAG'"; exit 1; }
[[ -n "${ASG:-}" ]] || { echo "::error::repository variable FINITH_MCP_ASG is not set"; exit 1; }

if ! aws ecr describe-images --repository-name "$ECR_REPO" --image-ids "imageTag=$TAG" >/dev/null 2>&1; then
  echo "::error::image $ECR_REPO:$TAG not found; wait for the image workflow of that commit to finish"
  exit 1
fi
PREV=$(aws ssm get-parameter --name "$TAG_PARAM" --query Parameter.Value --output text)
echo "$SERVICE: $PREV -> $TAG"
if [ "$PREV" = "$TAG" ]; then echo "already on $TAG; restarting anyway"; fi

restart() {  # $1 = tag being started (for the comment); returns 0 when the command succeeded
  local cid iid status=Pending out
  cid=$(aws ssm send-command --document-name "$DOC" \
    --targets "Key=tag:aws:autoscaling:groupName,Values=$ASG" \
    --parameters "Service=$SERVICE" \
    --comment "deploy $SERVICE $1 by ${GITHUB_ACTOR:-unknown}" \
    --query Command.CommandId --output text)
  for _ in $(seq 1 30); do  # find the instance the command went to
    iid=$(aws ssm list-command-invocations --command-id "$cid" \
      --query 'CommandInvocations[0].InstanceId' --output text 2>/dev/null || true)
    [[ "$iid" == i-* ]] && break
    sleep 2
  done
  [[ "$iid" == i-* ]] || { echo "::error::the restart command reached no instance"; return 1; }
  for _ in $(seq 1 120); do  # up to 10 minutes: an image pull can be slow
    status=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" \
      --query Status --output text 2>/dev/null || echo Pending)
    case "$status" in Pending|InProgress|Delayed) sleep 5 ;; *) break ;; esac
  done
  out=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" \
    --query StandardOutputContent --output text 2>/dev/null || true)
  echo "restart on $iid: $status"
  echo "$out"
  [ "$status" = Success ]
}

aws ssm put-parameter --name "$TAG_PARAM" --value "$TAG" --overwrite >/dev/null
if restart "$TAG"; then
  echo "deployed $SERVICE $TAG"
  echo "### Deployed \`$SERVICE\` \`$TAG\` (was \`$PREV\`)" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  exit 0
fi
echo "::error::$SERVICE did not come up on $TAG; rolling back to $PREV"
aws ssm put-parameter --name "$TAG_PARAM" --value "$PREV" --overwrite >/dev/null
if restart "$PREV"; then echo "rolled back to $PREV"; else echo "::error::rollback to $PREV also failed"; fi
exit 1
