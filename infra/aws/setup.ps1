param(
    [string]$Aws = 'aws',
    [string]$Profile = 'clinicflow',
    [switch]$ConfigureGitHub
)

$ErrorActionPreference = 'Stop'
$region = 'us-east-1'
$demoStack = 'clinicflow-demo'
$controlStack = 'clinicflow-control'
$repository = 'reno-vic/Clinicflow'

function Invoke-ClinicflowAws {
    param([string[]]$Arguments)
    $result = & $Aws --profile $Profile --region $region --no-cli-pager @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "AWS command failed: $($Arguments[0]) $($Arguments[1])."
    }
    return ($result -join "`n")
}

function Get-ClinicflowOutputs {
    param([string]$Name)
    $result = Invoke-ClinicflowAws @('cloudformation', 'describe-stacks',
        '--stack-name', $Name, '--query', 'Stacks[0].Outputs', '--output', 'json')
    $outputs = @{}
    foreach ($item in ($result | ConvertFrom-Json)) {
        $outputs[$item.OutputKey] = $item.OutputValue
    }
    return $outputs
}

$account = Invoke-ClinicflowAws @('sts', 'get-caller-identity', '--query', 'Account', '--output', 'text')
$stackQuery = "StackSummaries[?StackName=='clinicflow-demo' || StackName=='clinicflow-control'].{Name:StackName,Status:StackStatus}"
$stackJson = Invoke-ClinicflowAws @('cloudformation', 'list-stacks', '--query', $stackQuery, '--output', 'json')
$stacks = ConvertFrom-Json -InputObject $stackJson
$activeStacks = @($stacks | Where-Object { $_.Status -ne 'DELETE_COMPLETE' })
if ($activeStacks.Count -gt 0) {
    $activeStacks | ForEach-Object { Write-Host "$($_.Name) $($_.Status)" }
    throw 'A Clinicflow stack already exists. Review its status and expiry before provisioning again.'
}

$vpcId = Invoke-ClinicflowAws @('ec2', 'describe-vpcs', '--filters', 'Name=isDefault,Values=true',
    '--query', 'Vpcs[0].VpcId', '--output', 'text')
if ($vpcId -notmatch '^vpc-[0-9a-f]+$') {
    throw "An existing default VPC is required in $region."
}
$subnetData = Invoke-ClinicflowAws @('ec2', 'describe-subnets', '--filters',
    "Name=vpc-id,Values=$vpcId", 'Name=default-for-az,Values=true',
    '--query', 'Subnets[].{Id:SubnetId,Zone:AvailabilityZone}', '--output', 'json') |
    ConvertFrom-Json
$subnetIds = @($subnetData | Sort-Object Zone -Unique | Select-Object -First 2 -ExpandProperty Id)
if ($subnetIds.Count -ne 2) {
    throw 'Two default subnets in different availability zones are required for RDS.'
}

$engineJson = Invoke-ClinicflowAws @('rds', 'describe-db-engine-versions',
    '--engine', 'postgres', '--query', "DBEngineVersions[?starts_with(EngineVersion, '17.')].EngineVersion",
    '--output', 'json')
$engineVersions = $engineJson | ConvertFrom-Json
$postgresVersion = $engineVersions | Where-Object { $_ -match '^17\.[0-9]+$' } |
    Sort-Object { [version]$_ } -Descending | Select-Object -First 1
if (-not $postgresVersion) {
    throw "No PostgreSQL 17 minor version was returned for $region."
}
$orderable = Invoke-ClinicflowAws @('rds', 'describe-orderable-db-instance-options',
    '--engine', 'postgres', '--engine-version', $postgresVersion, '--db-instance-class', 'db.t4g.micro',
    '--query', "length(OrderableDBInstanceOptions[?StorageType=='gp3'])", '--output', 'text')
if ([int]$orderable -lt 1) {
    throw "PostgreSQL $postgresVersion is unavailable on db.t4g.micro with gp3 storage."
}

$oidcArn = "arn:aws:iam::${account}:oidc-provider/token.actions.githubusercontent.com"
$providers = Invoke-ClinicflowAws @('iam', 'list-open-id-connect-providers',
    '--query', 'OpenIDConnectProviderList[].Arn', '--output', 'json') | ConvertFrom-Json
if ($oidcArn -notin $providers) {
    Invoke-ClinicflowAws @('iam', 'create-open-id-connect-provider',
        '--url', 'https://token.actions.githubusercontent.com', '--client-id-list', 'sts.amazonaws.com') | Out-Null
} else {
    $audiences = Invoke-ClinicflowAws @('iam', 'get-open-id-connect-provider',
        '--open-id-connect-provider-arn', $oidcArn, '--query', 'ClientIDList', '--output', 'json') |
        ConvertFrom-Json
    if ('sts.amazonaws.com' -notin $audiences) {
        throw 'The existing GitHub OIDC provider is missing the sts.amazonaws.com audience.'
    }
}

$deleteAt = [DateTime]::UtcNow.AddDays(21).ToString('yyyy-MM-ddTHH:mm:ss')
Invoke-ClinicflowAws @('cloudformation', 'deploy', '--stack-name', $controlStack,
    '--template-file', (Join-Path $PSScriptRoot 'control.yml'), '--capabilities', 'CAPABILITY_IAM',
    '--parameter-overrides', "DemoStackName=$demoStack", "GitHubRepository=$repository",
    "DeleteAtUtc=$deleteAt") | Write-Host

$schedule = Invoke-ClinicflowAws @('scheduler', 'get-schedule', '--group-name', "$demoStack-expiry",
    '--name', "$demoStack-delete", '--output', 'json') | ConvertFrom-Json
$target = $schedule.Target.Input | ConvertFrom-Json
if ($schedule.State -ne 'ENABLED' -or $schedule.ScheduleExpression -ne "at($deleteAt)" -or
    $schedule.ScheduleExpressionTimezone -ne 'UTC' -or $target.StackName -ne $demoStack -or
    $schedule.Target.Arn -ne 'arn:aws:scheduler:::aws-sdk:cloudformation:deleteStack') {
    throw 'The scheduled deletion could not be verified. No demo resources were created.'
}

$control = Get-ClinicflowOutputs $controlStack
$subnetList = $subnetIds -join ','
Invoke-ClinicflowAws @('cloudformation', 'deploy', '--stack-name', $demoStack,
    '--template-file', (Join-Path $PSScriptRoot 'demo.yml'),
    '--parameter-overrides', "VpcId=$vpcId", "AppSubnetId=$($subnetIds[0])",
    "DatabaseSubnetIds=$subnetList", "RuntimeProfileName=$($control.RuntimeProfileName)",
    "PostgresVersion=$postgresVersion", "DeleteAtUtc=$($control.DeleteAtUtc)") | Write-Host

$demo = Get-ClinicflowOutputs $demoStack
Write-Host "Demo URL after GitHub deployment: $($demo.PublicUrl)/docs"
Write-Host "Scheduled deletion: $($control.DeleteAtUtc)"
Write-Host "GitHub variable AWS_DEPLOY_ROLE_ARN: $($control.GitHubDeployRoleArn)"

if ($ConfigureGitHub) {
    & gh variable set AWS_DEPLOY_ROLE_ARN --repo $repository --body $control.GitHubDeployRoleArn
    if ($LASTEXITCODE -ne 0) {
        throw 'The AWS stacks and schedule are active. The GitHub variable could not be set.'
    }
}
