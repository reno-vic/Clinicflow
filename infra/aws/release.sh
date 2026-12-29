#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "$(git ls-remote origin refs/heads/main | cut -f1)" != "$GITHUB_SHA" ]]; then
    echo "A newer commit is on main. Skipping this deployment."
    exit 0
fi

workdir=$(mktemp -d)
if ! aws cloudformation describe-stacks --stack-name clinicflow-demo \
    --query 'Stacks[0].Outputs' >"$workdir/outputs.json" 2>"$workdir/aws-error"; then
    if grep -Fq 'Stack with id clinicflow-demo does not exist' "$workdir/aws-error"; then
        echo 'The Clinicflow demo stack is absent. No resources will be recreated.'
        exit 0
    fi
    cat "$workdir/aws-error" >&2
    exit 1
fi

stack_output() {
    jq -er --arg key "$1" '.[] | select(.OutputKey == $key) | .OutputValue' "$workdir/outputs.json"
}

expires=$(stack_output DeleteAtUtc)
if (( $(date -u +%s) >= $(date -u -d "$expires" +%s) )); then
    echo "The Clinicflow demo expired at $expires. Skipping deployment."
    exit 0
fi

repository=$(stack_output RepositoryUri)
instance_id=$(stack_output InstanceId)
public_ip=$(stack_output PublicIp)
public_url=$(stack_output PublicUrl)

# A rerun can reuse the image for this commit if an earlier attempt already pushed it.
if ! aws ecr describe-images --repository-name "${repository#*/}" \
    --image-ids "imageTag=$GITHUB_SHA" >/dev/null 2>&1; then
    aws ecr get-login-password | docker login --username AWS --password-stdin "${repository%%/*}"
    docker build --tag "$repository:$GITHUB_SHA" .
    docker push "$repository:$GITHUB_SHA"
fi
digest=$(aws ecr describe-images --repository-name "${repository#*/}" \
    --image-ids "imageTag=$GITHUB_SHA" --query 'imageDetails[0].imageDigest' --output text)
image_uri="$repository@$digest"

{
    printf "bash -s -- %q %q <<'CLINICFLOW_DEPLOY'\n" "$image_uri" "$public_ip"
    cat infra/aws/deploy.sh
    printf '\nCLINICFLOW_DEPLOY\n'
} | jq -Rs '{commands: [.], executionTimeout: ["600"]}' >"$workdir/command.json"

command_id=''
for attempt in {1..12}; do
    if command_id=$(aws ssm send-command --document-name AWS-RunShellScript --instance-ids "$instance_id" \
        --parameters "file://$workdir/command.json" --comment "Deploy Clinicflow $GITHUB_SHA" \
        --query 'Command.CommandId' --output text 2>"$workdir/aws-error"); then
        break
    fi
    if ! grep -Fq 'InvalidInstanceId' "$workdir/aws-error"; then
        cat "$workdir/aws-error" >&2
        exit 1
    fi
    sleep 10
done
if [[ -z "$command_id" ]]; then
    cat "$workdir/aws-error" >&2
    exit 1
fi

for attempt in {1..70}; do
    if status=$(aws ssm get-command-invocation --command-id "$command_id" --instance-id "$instance_id" \
        --query Status --output text 2>"$workdir/aws-error"); then
        case "$status" in
            Success) break ;;
            Pending|InProgress|Delayed) ;;
            *)
                aws ssm get-command-invocation --command-id "$command_id" --instance-id "$instance_id" \
                    --query '{Status: Status, Error: StandardErrorContent}' --output json >&2
                exit 1
                ;;
        esac
    elif ! grep -Fq 'InvocationDoesNotExist' "$workdir/aws-error"; then
        cat "$workdir/aws-error" >&2
        exit 1
    fi
    sleep 9
done
if [[ "${status:-}" != Success ]]; then
    echo "Timed out waiting for SSM command $command_id." >&2
    exit 1
fi

curl --fail --silent --show-error --retry 18 --retry-delay 5 --retry-all-errors --max-time 8 "$public_url/health" |
    jq -e '.status == "ok"' >/dev/null
printf 'Clinicflow is ready at %s/docs. Scheduled deletion: %s.\n' "$public_url" "$expires" >>"$GITHUB_STEP_SUMMARY"
