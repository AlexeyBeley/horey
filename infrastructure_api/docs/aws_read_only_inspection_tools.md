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

## ELB and ACM (P1)

| Tool | Returns | Answers |
|------|---------|---------|
| `elb_get_listener_rules(load_balancer_name_or_arn)` | listeners (port, protocol, TLS policy, certificates, default actions) and rules by priority (conditions, forward weights, redirects, fixed responses, authentication without client secrets) | "why does this host/path go there, or return 404/503?" |
| `elb_get_attributes(load_balancer_name_or_arn)` | load balancer attributes (idle timeout, access logs, deletion protection...) and target group attributes (deregistration delay, stickiness, slow start) | "why 502/504, why sticky sessions misbehave?" |
| `acm_list_certificates(domain_contains, status, limit, region)` | ARN, domain, SANs, status, type, validity, days to expiry, in use | "which certificate covers this domain?" |
| `acm_get_certificate(certificate_arn)` | + validation method/status and DNS record per domain, renewal status, resources using it | "why does TLS fail: expired, not validated?" |

## ECS extras (P1)

| Tool | Returns | Answers |
|------|---------|---------|
| `ecs_get_task_definition(family_or_arn)` | roles, cpu/memory, network mode, containers (image, ports, health check, environment variable NAMES, secrets as ARN references, logs), volumes | "what is the service supposed to run?" (values never returned) |
| `ecs_list_container_instances(cluster_name, limit)` | EC2 id, status, agent connected/version, tasks, remaining/registered CPU and memory | "why can't tasks be placed?" |
| `ecs_describe_capacity_providers(names, limit)` | ASG, managed scaling, termination protection | "why doesn't the cluster scale out?" |
| `application_autoscaling_describe(service_namespace, resource_id, activities_limit)` | scalable targets, policies, newest activities with causes | "why did the service scale, or not?" |

## EC2 / VPC networking and instances (P1)

Region-wide (any VPC), unlike the `ec2_*` tools of EC2API which work in the environment VPC.

| Tool | Returns | Answers |
|------|---------|---------|
| `ec2_list_security_groups(name_contains, vpc_id, tags, limit)` | rules (CIDRs, prefix lists, referenced groups), ENIs using each | "why can't A reach B?", "is this group used?" |
| `ec2_list_network_interfaces(ip_address, subnet_id, description_contains, vpc_id, limit)` | IPs, type, description, requester, attachment, groups | "who owns 10.10.49.217?" (load balancer node, ECS task, Lambda...) |
| `ec2_list_subnets`, `ec2_list_route_tables`, `ec2_list_network_acls`, `ec2_list_vpcs`, `ec2_list_nat_gateways`, `ec2_list_vpc_endpoints` | CIDRs, AZs, free IPs, routes and targets (blackholes), NACL entries, NAT state and IPs, endpoint services and private DNS | connectivity debugging |
| `ec2_list_reachability_analyses`, `ec2_get_reachability_analysis(analysis_id)` | existing Reachability Analyzer results: path found, blocking component explanations | "which component blocks the path?" Nothing is started: starting an analysis creates resources and costs money |
| `ec2_describe_instance_status(instance_ids)` | system/instance/EBS status checks, scheduled events | "why is the instance impaired?" |
| `ec2_get_console_output(instance_id, latest, max_chars)` | the tail of the console log, credentials scrubbed | "why doesn't it boot?" |
| `ec2_list_volumes(instance_id, state, limit)`, `ec2_list_snapshots(volume_id, state, limit)` | volume type/size/IOPS/encryption/attachments; own snapshots' state and progress | storage problems |

## IAM and audit (P1)

| Tool | Returns | Answers |
|------|---------|---------|
| `iam_get_role(role_name)` | trust policy, attached policies, inline policy names, boundary, last used, tags | "what can this role do, who can assume it?" |
| `iam_get_policy_document(policy_arn` or `role_name, inline_policy_name)` | the policy document | "what exactly does this policy allow?" |
| `iam_simulate_principal_policy(principal_arn, actions, resource_arns, context)` | allowed / implicitDeny / explicitDeny per action and resource, matched statements | "why was this denied?" |
| `sts_decode_authorization_message(encoded_message)` | the decoded failure context | "what does this encoded AccessDenied message say?" |
| `iam_list_roles`, `iam_list_instance_profiles` | names, ARNs, trust policies / roles | "what is the role's exact name?" |
| `iam_get_account_summary()` | entity counts and quotas | "did we hit an IAM quota?" |
| `iam_get_access_key_last_used(access_key_id)` | owner, last use (metadata only) | "whose key is this?" |
| `cloudtrail_lookup_events(event_name, resource_name, username, event_source, start_time, end_time, include_request_parameters, limit, region)` | time, event, principal, source IP, resources, error; request parameters on demand (secrets redacted), never response elements | "who changed this, and when?" |
| `resourcegroupstagging_get_resources(tag_filters, resource_types, limit, region)` | ARNs and tags | "what are all the resources of this component?" |
