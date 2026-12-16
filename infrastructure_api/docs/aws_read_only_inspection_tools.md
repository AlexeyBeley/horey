# Read-only AWS inspection tools

MCP tools of `horey.infrastructure_api` for debugging AWS infrastructure: they never change anything and never read
customer data. Exposed as `infrastructure_api_<service>_<verb>_<noun>`, e.g. `infrastructure_api_elb_list_load_balancers`.

Every tool:

* takes an optional `configuration_name` (from `infrastructure_api_list_configurations`); the account and region
  come from that configuration;
* calls only Describe/List/Get style operations through `horey.aws_api` `ReadOnlyClient`, which refuses anything
  not allowlisted in the API class `AWS_OPERATIONS`, not read-only by name, or reading data
  (`ReadOnlyClient.FORBIDDEN_OPERATIONS`);
* returns JSON with snake_case keys and ISO 8601 UTC timestamps; list tools return
  `{"items": [...], "count": n, "truncated": bool}` and take `limit` (default 50, max 500);
* reports AWS errors as `<AWS code> (<category>) calling <service> <operation>: <AWS message>`, category being
  `not_found`, `access_denied`, `throttling`, `invalid_request` or `other`, e.g.
  `LoadBalancerNotFound (not_found) ...` vs `AccessDenied (access_denied) ...`.

Code: `horey/infrastructure_api/*_inspection_api.py` (AWS calls, redaction) and
`horey/infrastructure_api/mcp_tools/*_inspection_api_mcp_tools.py` (formatting).

## IAM

Attach [aws_read_only_inspection_policy.json](aws_read_only_inspection_policy.json) to the role of the MCP service.
It lists exactly the actions the tools call (no wildcards) and is generated from the `AWS_OPERATIONS` of the
inspection API classes; a unit test fails when it is out of date:

    python -m horey.infrastructure_api.inspection_apis > docs/aws_read_only_inspection_policy.json

Never grant these for the inspection tools (the tools refuse them even when granted). They are not added as an
explicit `Deny` because other tools of the same MCP service may need some of them (e.g. `infrastructure_api_get_secret`
needs `secretsmanager:GetSecretValue`):

| Denied action | Why |
|---------------|-----|
| `s3:GetObject`, `s3:GetObjectVersion`, `s3:ListBucket`, `s3:ListBucketVersions` | object contents and keys |
| `dynamodb:Scan`, `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:BatchGetItem`, `dynamodb:PartiQLSelect` | table items |
| `ssm:GetParameter`, `ssm:GetParameters`, `ssm:GetParametersByPath`, `ssm:GetParameterHistory` | parameter values |
| `secretsmanager:GetSecretValue`, `secretsmanager:BatchGetSecretValue` | secret values |
| `iam:GetCredentialReport`, `iam:GenerateCredentialReport` | credential report |
| `ses:GetSuppressedDestination` | email addresses |
| `kms:Decrypt` | decrypted data |

## Finding a service address (P0)

| Tool | Returns | Answers |
|------|---------|---------|
| `elb_list_load_balancers(name_contains, tags, limit)` | name, ARN, type, scheme, state, DNS name, VPC, AZs, security groups, tags | "list load balancers by name -> DNS name" |
| `elb_get_target_health(target_group_arn_or_name)` | per target: id/IP, port, AZ, state, reason, description; counts by state; health check settings | "why is the service behind the load balancer down?" |
| `ecs_list_services(cluster_name, name_contains, limit)` | name, status, launch type, desired/running/pending, task definition, load balanced | "what runs in this cluster?" |
| `ecs_get_service(cluster_name, service_name, events_limit)` | + load balancers (target group, container, port), network configuration, service discovery, deployments, newest events | "which target group fronts this service, why is it unhealthy?" |
| `ecs_list_tasks(cluster_name, service_name, desired_status, include_stopped_recent, limit)` | task id, status, health, stop code/reason, container exit codes and reasons, ENI private/public IPs | "what are the service's IPs, why did the task crash?" |
| `ecs_get_task(cluster_name, task_id)` | one task, as above | "why did this task stop?" |
| `route53_list_hosted_zones(name_contains, private_only, limit)` | id, name, private flag, record count, VPCs of private zones | "which zone holds the service name?" |
| `route53_list_records(hosted_zone_id_or_name, name_contains, type, limit)` | name, type, TTL, values or alias target, routing policy | "what is the friendly DNS name of the load balancer?" |

Typical flow: `ecs_get_service` -> target group ARN -> `elb_get_target_health` (healthy task IPs, load balancer ARN)
-> `elb_list_load_balancers` (DNS name, scheme) -> `route53_list_records` (alias pointing to that DNS name).
The address is `<scheme>://<friendly name or load balancer DNS name>[:<listener port>]/<path>`.
