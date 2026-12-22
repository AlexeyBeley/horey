# Read-only AWS inspection tools

MCP tools of `horey.infrastructure_api` for debugging AWS infrastructure: they never change anything and never read
customer data. Exposed as `infrastructure_api_<service>_<verb>_<noun>`, e.g. `infrastructure_api_elb_list_load_balancers`.

Every tool:

* takes an optional `configuration_name` (from `infrastructure_api_list_configurations`); the account and region
  come from that configuration;
* calls only Describe/List/Get style operations, explicitly, with the environment's `horey.aws_api` clients:
  `environment_api.aws_api.<service>_client.<operation>_raw(region, request)` for single calls and
  `yield_<operation>_raw(region, request)` for lists (pages requested only while needed). There is no read-only guard
  in the code: the IAM role the MCP service runs as is the guard (see IAM below);
* returns JSON with snake_case keys and ISO 8601 UTC timestamps; list tools return
  `{"items": [...], "count": n, "truncated": bool}` and take `limit` (default 50, max 500);
* reports AWS errors as `<AWS code> (<category>) calling <service> <operation>: <AWS message>`, category being
  `not_found`, `access_denied`, `throttling`, `invalid_request` or `other`, e.g.
  `LoadBalancerNotFound (not_found) ...` vs `AccessDenied (access_denied) ...`.

AWS errors are `horey.aws_api` `AWSAPIError`, raised at once (no retries; botocore retries throttling).

Code: `horey/infrastructure_api/*_inspection_api.py` and `cloudtrail_api.py` (AWS calls, redaction) and
`horey/infrastructure_api/mcp_tools/*_inspection_api_mcp_tools.py`, `cloudtrail_api_mcp_tools.py` (formatting).

## IAM

The IAM role is the only read-only guard: attach [aws_read_only_inspection_policy.json](aws_read_only_inspection_policy.json)
to the role of the MCP service. It lists exactly the actions the tools call (no wildcards) and is generated from the
`AWS_OPERATIONS` of the inspection API classes and `CloudtrailAPI`. Unit tests fail when it is out of date, when an
`AWS_OPERATIONS` entry contains a forbidden action, or when a test stubs an AWS call missing from it:

    python -m horey.infrastructure_api.inspection_apis > docs/aws_read_only_inspection_policy.json

Never grant these for the inspection tools (the policy generator refuses them). They are not added as an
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
| `es:ESHttpGet`, `es:ESHttpPost`, `es:ESHttpPut`, `es:ESHttpDelete`, `es:ESHttpHead`, `es:ESHttpPatch`, `es:ESCrossClusterGet` | OpenSearch data plane: index contents, search, the cluster REST API (`ESHttpGet`, `ESHttpHead` and `ESCrossClusterGet` have the IAM access level Read) |
| `lambda:InvokeFunction`, `lambda:InvokeFunctionUrl`, `lambda:InvokeAsync`, `cloudfront:TestFunction` | running code |
| `lambda:UpdateFunctionCode`, `lambda:UpdateFunctionConfiguration`, `cloudfront:CreateInvalidation`, `cloudfront:UpdateDistribution`, `cloudfront:DeleteDistribution`, `cloudfront:UpdateFunction`, `cloudfront:PublishFunction` | changing functions or the edge (write actions, listed so the generator refuses them explicitly) |

`lambda:GetFunction` is in the policy although its response contains a pre-signed URL of the function's code zip
(valid 10 minutes): `lambda_get_function_code` needs it. Function code is not customer data; the URL is treated as a
credential and never returned or logged, and no IAM `s3` action is used to download it.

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
| `resourcegroupstagging_get_resources(tag_filters, resource_types, limit, region)` | ARNs and tags | "what are all the resources of this component?" |

## CloudTrail

Management events only (no S3 object or Lambda invoke data events), 90 days of history, events appear 5-15 minutes
after the call. LookupEvents filters on one attribute and allows 2 requests per second per region: the most selective
given filter is sent, the others are applied to the results. `user_name` is the CloudTrail `Username`: the IAM user
name, but the role session name for assumed roles. IAM, STS, CloudFront and Route 53 events are recorded in
us-east-1.

| Tool | Returns | Answers |
|------|---------|---------|
| `cloudtrail_lookup_events(start_time, end_time, user_name, event_name, event_source, resource_name, resource_type, access_key_id, read_only, errors_only, limit, region)` | time, event, user name, principal ARN and type, session issuer, access key id, source IP, user agent, resources, error; never request/response bodies | "what did user X do in the last 20 minutes?", "who changed this, and when?" |
| `cloudtrail_lookup_events_all_regions(... regions, limit_per_region)` | the same across regions (default all enabled), de-duplicated, plus `regions_with_events`, `skipped_regions`, `incomplete_regions` | "did this user do anything anywhere?" |
| `cloudtrail_get_event(event_id, start_time, region, max_chars)` | one event with request parameters and response elements as JSON text, secrets redacted, truncated | "what exactly did this call change?" |
| `cloudtrail_list_trails(region)` | trails, S3 bucket, CloudWatch Logs log group, logging status, last delivery | "can older events be queried with `run_insights_query`?" |
| `cloudtrail_summarize_activity(user_name, access_key_id, event_source, start_time, end_time, limit, region)` | counts by service and event, read/write, errors by code, source IPs, user agents, principals, first/last time | "summarize what this user did today" |

## EKS (P2)

| Tool | Returns | Answers |
|------|---------|---------|
| `eks_list_clusters`, `eks_get_cluster(cluster_name)` | version, status, endpoint and public/private access, VPC config, logging, OIDC issuer, health issues, tags (no CA data) | "why can't kubectl connect?" |
| `eks_list_nodegroups(cluster_name)`, `eks_get_nodegroup(cluster_name, nodegroup_name)` | status, AMI/capacity type, instance types, scaling, launch template, labels, taints, health issues | "why don't nodes join / scale?" |
| `eks_list_fargate_profiles`, `eks_list_addons`, `eks_list_access_entries` | selectors and roles; add-on versions/health (no configuration values); principal to Kubernetes user/groups | "why are pods Pending, why Unauthorized?" |

Kubernetes API tools (pods, logs, events, services) are not provided: the MCP service has no way to authenticate to
cluster APIs. Adding them needs an EKS access entry for the MCP role and a Kubernetes RBAC "view"-like role without
secrets.

## SES (P2)

Email addresses are never returned: email identities, receipt rule recipients and bounce senders are masked
(`***@horey.com`), suppressed destinations are only counted, no templates, contacts or message contents.

| Tool | Returns | Answers |
|------|---------|---------|
| `sesv2_get_account` | sandbox or production, sending enabled, enforcement status, quota and sent count, suppression, VDM | "why can't we send?" |
| `sesv2_list_email_identities`, `sesv2_get_email_identity(identity)` | type, verification, DKIM status and token count, MAIL FROM, configuration set, policy names | "is the domain verified, is DKIM OK?" |
| `sesv2_list_configuration_sets`, `sesv2_get_configuration_set(name)` | options and event destinations (SNS / Firehose / CloudWatch / EventBridge, event types, targets) | "why don't bounce events arrive?" |
| `sesv2_list_dedicated_ip_pools`, `sesv2_get_dedicated_ips(pool_name)` | IPs, warmup status | dedicated IP problems |
| `sesv2_get_suppressed_destination_summary(max_scanned)` | counts by reason | "how many addresses are suppressed?" |
| `ses_get_send_statistics` | two weeks of 15-minute buckets, totals, bounce/complaint rates | reputation problems |
| `ses_list_receipt_rule_sets`, `ses_describe_active_receipt_rule_set` | inbound rules: recipients (domains), actions (S3, SNS, Lambda), TLS, enabled | "why doesn't inbound email arrive?" |

## DynamoDB metadata (P2)

Never items (no Scan, Query, GetItem, BatchGetItem, PartiQL).

| Tool | Returns | Answers |
|------|---------|---------|
| `dynamodb_list_tables`, `dynamodb_describe_table(table_name)` | keys, billing mode and capacity, GSIs/LSIs, approximate item count and size, stream, TTL, PITR, deletion protection, replicas, encryption | "how is the table configured?" |
| `dynamodb_describe_continuous_backups`, `dynamodb_describe_time_to_live`, `dynamodb_list_backups`, `dynamodb_describe_limits` | PITR window, TTL attribute, backups, capacity quotas | backup / quota questions; throttling via `cloudwatch_get_metric_data` |

## S3 bucket configuration (P2)

Never objects or keys (no ListBucket, GetObject, HeadObject, presigned URLs).

| Tool | Returns | Answers |
|------|---------|---------|
| `s3_list_buckets(name_contains, limit)` | name, creation date, region | "which buckets exist?" |
| `s3_get_bucket_config(bucket_name, sections)` | per section or `not_configured`: policy, policy status, public access block, ACL grantee types, encryption, versioning, lifecycle, replication, notifications, logging, tags, location, CORS, website, ownership, object lock | "why AccessDenied, is it public, why no events?" |

## Route 53 extras, CloudWatch metrics, SSM (P2)

| Tool | Returns | Answers |
|------|---------|---------|
| `route53_list_health_checks`, `route53_get_health_check_status(health_check_id)` | health check config; per checker region status | "why did DNS fail over?" |
| `route53_test_dns_answer(hosted_zone_id, record_name, record_type, resolver_ip, edns0_client_subnet_ip)` | what Route 53 answers | routing policy questions |
| `route53_list_query_logging_configs(hosted_zone_id)` | query log groups | "where are the DNS query logs?" |
| `route53resolver_list_rules(domain_contains)`, `route53resolver_list_endpoints` | forwarding rules with target IPs and VPC associations; endpoints with IPs | "why does a private domain resolve differently in the VPC?" |
| `cloudwatch_list_metrics(namespace, metric_name, dimensions)`, `cloudwatch_get_metric_data(namespace, metric_name, dimensions, stat, period, start_time, end_time)` | metric dimensions; datapoints | ECS CPU/memory, ALB 5XX / response time / unhealthy hosts, DynamoDB throttles, SES reputation |
| `ssm_list_parameter_metadata(name_prefix)` | name, type, version, tier, last modified (never values) | "does the parameter exist, who changed it?" |

## ElastiCache and Secrets Manager metadata (P3)

Never passwords or secret values in results. `elasticache_validate_user_auth` is the only inspection tool reading a
secret value: it does so on the MCP server, like `infrastructure_api_get_secret`, so it needs
`secretsmanager:GetSecretValue` (not in the read-only policy) and a network path (VPC, security group, TLS port) from
the MCP server to the cache.

| Tool | Returns | Answers |
|------|---------|---------|
| `elasticache_list_serverless_caches(name_contains, limit)`, `elasticache_get_serverless_cache(name)` | status, engine, endpoint and reader endpoint, security groups, subnets, `user_group_id` and the attached `user_group` (members, status, pending changes) | "is the user group attached to the cache?" |
| `elasticache_list_user_groups(limit)`, `elasticache_get_user_group(user_group_id)` | status, member user ids, pending changes, attached replication groups and serverless caches | "which users can reach the cache?" |
| `elasticache_list_users(limit)`, `elasticache_get_user(user_id)` | user name, status, access string, authentication type and password count, user groups (AWS never returns passwords) | "is the user active, what may it run?" |
| `elasticache_validate_user_auth(cache_name, user_id, secret_name, secret_key, secret_region)` | `ok` and the server error only (e.g. `WRONGPASS`), user status, whether the user is in the cache's user group; never the password | "does the password in the secret work?" |
| `elasticache_describe_events(source_type, source_identifier, duration_minutes, limit)` | events of the last 1-20160 minutes | "what changed on the cache / user group?" |
| `secretsmanager_describe_secret(secret_name, region)` | created, last changed, last accessed, last rotated dates, rotation, KMS key, version stages, replication, tags; never the value | "was the secret changed after the app started?" |

## OpenSearch Service domains (P4)

The AWS control plane of Amazon OpenSearch Service (boto3 `opensearch`, IAM prefix `es:`): domain status,
configuration, configuration changes and how long they took, engine upgrades. Never the data plane (indices,
documents, search, cluster REST API: the `opensearch_api_*` tools), never a write operation. Every tool takes
`region` (default the environment region): a domain often lives in another region than the environment, e.g. one
domain shared by several environments. Durations are `duration_seconds` and `duration_human` (`1h 23m 05s`) with
the `start_time` and `end_time` they come from; a change still running is measured until now with
`in_progress: true`; when AWS gives no end time, `duration_seconds` is null and `reason` says why.

| Tool | Returns | Answers |
|------|---------|---------|
| `opensearch_get_update_durations(domain_name, start_time, end_time, include_service_initiated, limit, region)` | every update of the domain in the window, newest first: change id, API call, initiated by (CUSTOMER / SERVICE), principal, requested option names (never values), status, start, end, duration, in progress, blue/green; calls that changed nothing (failed, dry runs, eligibility checks) in `skipped_events` | "how long did the last update of domain X take, what changed, who started it, is it finished?" |
| `opensearch_list_domains(name_contains, engine_type, limit, region)` | name, ARN, engine version, processing flags and status, endpoints, cluster summary, service software, latest change | "which domains are there, is one being modified?" |
| `opensearch_describe_domain(domain_name, region)` | the full domain status: latest change, properties changing now, service software, off-peak window, Auto-Tune, cluster, EBS, VPC, access policy text, advanced options (no password) | "how is the domain configured, what is changing now?" |
| `opensearch_get_change_progress(domain_name, change_id, region)` | one configuration change: status, stages, completed/pending properties, duration, approximate stage timeline, blue/green | "where is this change, which stage took long?" |
| `opensearch_get_upgrade_history(domain_name, limit, region)` | engine upgrades and eligibility checks (AWS keeps 10): steps, status, issues; duration only while running | "when was the engine upgraded, did it fail?" |
| `opensearch_describe_domain_config(domain_name, summary, region)` | every option with its status and `recently_updated` (options by update date); `summary` (default true): the access policy as statement count, principals, sorted IP allow-list (first 50), its count and hash, and the policy hash (equal policies, equal hashes); `summary=false`: the policy text | "which setting changed last?", "did the access policy change?" |
| `opensearch_describe_domain_health(domain_name, region)`, `opensearch_describe_domain_nodes(domain_name, limit, region)` | cluster health, node and shard counts per AZ; nodes with type, AZ, instance type, status, storage and counts | "is the domain healthy, did a blue/green change double the nodes?" |
| `opensearch_list_domain_packages(domain_name, limit, region)` | packages associated with the domain (dictionaries, plugins, licenses, configurations): type, version, association status and errors | "which plugins must be compatible with the target version?" |
| `opensearch_get_domain_metrics(domain_name, presets, metrics, window, end_time, period, include_datapoints, client_id, region)` | CloudWatch `AWS/ES` metrics over a fixed window (whole periods, end aligned down to the period) in one `GetMetricData` call: per metric the statistic's minimum, maximum, average, last value, datapoint count; `no_data` lists metrics without datapoints. Presets `health`, `resources`, `traffic`, `alerting`, plus extra metrics (`Name` or `Name:Statistic`, percentiles included) | "was the cluster red, short of memory or rejecting searches during the window, and how does it compare with before the upgrade?" |
| `opensearch_list_scheduled_actions`, `opensearch_list_domain_maintenances`, `opensearch_get_domain_maintenance_status`, `opensearch_get_dry_run_progress`, `opensearch_list_versions`, `opensearch_get_compatible_versions`, `opensearch_describe_domain_auto_tunes` | scheduled service software updates and Auto-Tune actions; node reboots and process restarts with durations; whether a planned change needs blue/green; versions and upgrade paths | "why did the domain update when nobody changed it?", "will this change be blue/green?" |

`opensearch_get_update_durations` joins three sources, de-duplicated by change id: CloudTrail calls on the domain
(`UpdateDomainConfig`, `UpgradeDomain`, `StartServiceSoftwareUpdate`, `AssociatePackage(s)` and the legacy
Elasticsearch names; the change id is in the response elements) joined to `DescribeDomainChangeProgress`; the latest
change of `DescribeDomain` (the only source of changes AWS starts itself); `GetUpgradeHistory`. Records of one update
without a common change id are merged when their start times are at most 5 minutes apart (`matched_by_time`): an
upgrade history entry and its `UpgradeDomain` call, a call returning no change id (`StartServiceSoftwareUpdate`) and
the latest change. Known gaps: CloudTrail keeps 90 days (an older `start_time` is clamped and flagged); AWS-started
changes other than the latest one are not visible (no AWS API lists past changes); `GetUpgradeHistory` gives no end
time; EventBridge "Amazon OpenSearch Service" notifications cannot be read back.

Metrics: `opensearch_get_domain_metrics` (presets, summary statistics, fixed windows: two runs before and after an
upgrade compare), or `cloudwatch_get_metric_data` with `AWS/ES` for one metric's datapoints (`ClusterStatus.green|yellow|red`,
`Nodes`, `CPUUtilization`, `JVMMemoryPressure`, `FreeStorageSpace`; dimensions `DomainName` and `ClientId` = the
account id) in the domain's region.

## CloudFront and Lambda@Edge

CORS, CSP, framing (X-Frame-Options / `frame-ancestors`), TLS and caching problems of sites served by CloudFront.
CloudFront is a global service: the `cloudfront_*` tools always call us-east-1, whatever the configuration region,
and Lambda@Edge functions and CloudFront certificates live in us-east-1. Origin custom header values (e.g. a shared
secret header the origin checks) are never returned, only their names.

| Tool | Returns | Answers |
|------|---------|---------|
| `cloudfront_list_distributions(domain_contains, alias_contains, limit)` | id, ARN, CloudFront domain, aliases, status, enabled, comment, origins, certificate, price class, HTTP version, WAF web ACL, `has_lambda_edge`, `has_cloudfront_functions` | "which distribution serves app.horey.com?" |
| `cloudfront_get_distribution(distribution_id_or_domain_or_alias)` | the live configuration: origins (S3 / custom, OAC / OAI, custom header names, protocols), cache behaviors (policies, legacy forwarded values, Lambda@Edge and function associations), error responses, viewer certificate, restrictions, logging, ETag, tags, and `diagnostics` (below) | "how is the site configured, where do its headers come from?" |
| `cloudfront_get_response_headers_policy(policy_id)`, `cloudfront_list_response_headers_policies(type, limit)` | CORS config, security headers (CSP, X-Frame-Options, HSTS, referrer policy...), custom and removed headers | "which CSP / CORS headers does CloudFront add?" |
| `cloudfront_get_cache_policy(policy_id)` | TTLs, headers / cookies / query strings in the cache key, compression, `origin_in_cache_key` | "is the response cached per Origin?" |
| `cloudfront_get_origin_request_policy(policy_id)` | headers / cookies / query strings forwarded to the origin, `forwards_origin_header` | "does the origin see the Origin header?" |
| `cloudfront_get_function(name, stage)` | CloudFront Function metadata and code (credentials scrubbed) | "what does the viewer-request / viewer-response function do?" |
| `lambda_get_function(function_name_or_arn, qualifier, region)` | runtime, handler, role, memory, timeout, code size and SHA-256, state, layers, VPC, environment variable NAMES (never values) | "which Lambda@Edge version runs, is it healthy?" |
| `lambda_list_versions(function_name_or_arn, region, limit)` | versions newest first with code SHA-256 | "did the code change between versions?" |
| `lambda_get_function_code(function_name_or_arn, qualifier, region, max_chars)` | the text of the .js / .mjs / .cjs / .py / .json files outside node_modules (at most 25), each cut to `max_chars`, credentials scrubbed; counts of skipped files | "which headers does the Lambda@Edge function set?" |
| `http_probe(url, method, origin, request_headers, follow_redirects)` | status, response headers, TLS (version, verified, certificate subject / SANs / issuer / expiry, also when verification fails), DNS answers, timings, `cors_verdict` when `origin` is given | "what does a browser actually receive, before and after the fix?" |

`cloudfront_get_distribution` `diagnostics` (facts only, null when a policy or the certificate could not be read,
see `errors`):

* `certificate_status` (the ACM status, `MISSING`, `CLOUDFRONT_DEFAULT`), `alias_covered_by_certificate`,
  `aliases_not_covered`;
* for the default cache behavior, and per path pattern in `cache_behaviors`: `cors_headers_sources` - where CloudFront
  itself can add CORS headers: `response_headers_policy` (a policy with a CORS config), `lambda_edge` or
  `cloudfront_function` (viewer / origin-response associations: read the code to confirm); `cors_headers_source` is
  that one source, `multiple` or `none` (only the origin's own headers pass through);
  `origin_header_in_cache_key` and `forwards_origin_header`, from the cache policy, the origin request policy or the
  legacy forwarded values;
* `s3_origin_cors_notes`: behaviors whose S3 origin gets no CORS headers from CloudFront.

`lambda_get_function` / `lambda_get_function_code` region: the `region` argument, else the ARN's region, else
us-east-1 for a Lambda@Edge replica name (`us-east-1.<name>`, also inside a replica ARN), else the environment region.
The code zip (at most 2 MiB) is downloaded with the pre-signed URL on the MCP server and unzipped in memory.

`http_probe` is not an AWS call: the request leaves from the MCP server's egress IP. It sends only GET, HEAD or
OPTIONS (with `origin`, OPTIONS is a CORS preflight), HTTP/1.1, 5 s timeout, never reads the body, redacts Set-Cookie
values and caps header values at 2 KiB. DNS, connection, TLS and HTTP failures are returned in `error`. SSRF guard:
http/https only, no credentials in the URL, the host is resolved first and refused unless every address is public
(private, loopback, link-local - the instance metadata address included -, shared, unique local and multicast ranges
are refused), the connection goes to the checked address, and every redirect is checked again. A configuration can
restrict the reachable hosts with `http_probe_allowed_hosts`, e.g. `["*.horey.com", "horey.com"]`.

Flow for a CORS / CSP / framing problem on a CloudFront site:

1. `cloudfront_list_distributions(alias_contains="app.horey.com")` -> the distribution id.
2. `cloudfront_get_distribution(id)`: read `diagnostics` and the behavior matching the failing path.
3. A `response_headers_policy_id`: `cloudfront_get_response_headers_policy` (CORS origins, CSP, X-Frame-Options).
   Lambda@Edge associations: `lambda_get_function_code(arn)` (the ARN pins the version). Function associations:
   `cloudfront_get_function`.
4. `cloudfront_get_cache_policy`: is `Origin` in the cache key? Without it a cached response for one origin is served
   to the others.
5. `acm_get_certificate(certificate_arn)` (us-east-1): expired, alias not covered?
6. S3 origin: `s3_get_bucket_config(bucket, sections=["cors"])`.
7. `http_probe(url, origin="https://app.horey.com", method="OPTIONS")` to see the real headers, before and after a fix.

## Write tools

Not read-only: annotated `destructive`, so MCP clients ask for approval before each call. Their actions are not in
the read-only policy; grant them to the MCP service role separately.

| Tool | Does | IAM |
|------|------|-----|
| `ecs_set_desired_count(cluster_name, service_name, desired_count)` | sets only the desired count (0-1000), e.g. 0 to stop a crash loop; returns previous / new desired, running, pending counts and the Application Auto Scaling target with a warning when its capacity range would move the count back | `ecs:UpdateService` |

## Changelog

* Bug fixes: `get_environment` reports subnet Name tag mismatches as `warnings` (the old error message had the actual
  tag and the template-generated name swapped); `get_load_balancer` reports `LoadBalancerNotFound` with the closest
  names or `LoadBalancerNotActive` with the state instead of "Could not update load balancer information".
* P0, P1, P2 read-only inspection tools above, the generated IAM policy.
* P3: ElastiCache serverless caches, users, user groups, events, AUTH check; `secretsmanager_describe_secret`;
  write tool `ecs_set_desired_count`. IAM policy: + `elasticache:DescribeServerlessCaches`,
  `elasticache:DescribeUserGroups`, `elasticache:DescribeUsers`, `elasticache:DescribeEvents`,
  `secretsmanager:DescribeSecret`.
* P4: OpenSearch Service domains (`opensearch_*`, `OpenSearchInspectionAPI`, new `horey.aws_api` `OpensearchClient`
  for the boto3 `opensearch` client; `ElasticsearchClient` unchanged). `CloudtrailAPI.lookup_events` takes
  `include_bodies` and `predicate`. IAM policy: + `es:ListDomainNames`, `es:DescribeDomains`, `es:DescribeDomain`,
  `es:DescribeDomainConfig`, `es:DescribeDomainChangeProgress`, `es:GetUpgradeHistory`, `es:GetUpgradeStatus`,
  `es:DescribeDomainHealth`, `es:DescribeDomainNodes`, `es:ListScheduledActions`, `es:ListDomainMaintenances`,
  `es:GetDomainMaintenanceStatus`, `es:DescribeDryRunProgress`, `es:ListVersions`, `es:GetCompatibleVersions`,
  `es:DescribeDomainAutoTunes`; the `es:ESHttp*` and `es:ESCrossClusterGet` data-plane actions are forbidden.
* Snapshot feature (OpenSearch): `opensearch_describe_domain_config` summarizes the access policy by default
  (`summary=false` for the text); new `opensearch_list_domain_packages` and `opensearch_get_domain_metrics`
  (`MonitoringInspectionAPI.get_metrics_data`: several metrics per `GetMetricData` request, pages followed). New
  `horey.aws_api` `OpensearchClient.yield_list_packages_for_domain_raw`. IAM policy: + `es:ListPackagesForDomain`.
* OpenSearch AWS snapshot provider (`horey.infrastructure_api.opensearch_aws_snapshot`): reads only through the
  inspection APIs above; its preflight gate checks the credentials with `IAMInspectionAPI.get_caller_identity` (new
  `horey.aws_api` `STSClient.get_caller_identity_raw`). IAM policy: + `sts:GetCallerIdentity` (allowed to every
  identity: listed so the policy names every call).
* No `ReadOnlyClient` guard: the inspection APIs call explicit `*_raw` / `yield_*_raw` methods of the environment's
  `horey.aws_api` clients (new `CloudTrailClient`, `ResourceGroupsTaggingAPIClient`, `Route53ResolverClient`); the
  IAM role is the guard. Errors: `horey.aws_api` `AWSAPIError` (was `AWSReadOnlyError`). CloudTrail tools moved from
  `IAMInspectionAPI` to `CloudtrailAPI`: `cloudtrail_lookup_events` takes `user_name` (was `username`),
  `access_key_id`, `resource_type`, `read_only`, `errors_only`, returns `events`/`complete` and no request parameters
  (see `cloudtrail_get_event`); new `cloudtrail_lookup_events_all_regions`, `cloudtrail_get_event`,
  `cloudtrail_list_trails`, `cloudtrail_summarize_activity`. IAM policy: + `cloudtrail:DescribeTrails`,
  `cloudtrail:GetTrailStatus`, `ec2:DescribeRegions`.
* CloudFront and Lambda@Edge: `cloudfront_*` (`CloudFrontInspectionAPI`), `lambda_*` (`LambdaInspectionAPI`),
  `http_probe` (`HTTPProbeAPI`, no AWS call; new configuration value `http_probe_allowed_hosts`). New
  `horey.aws_api` raw methods: `CloudfrontClient` `yield_list_distributions_raw`, `get_distribution_raw`,
  `list_tags_for_resource_raw`, `get_response_headers_policy_raw`, `yield_list_response_headers_policies_raw`,
  `get_cache_policy_raw`, `get_origin_request_policy_raw`, `get_function_raw`, `describe_function_raw`;
  `LambdaClient` `get_function_raw`, `get_function_configuration_raw`, `yield_list_versions_by_function_raw`.
  IAM policy: + `cloudfront:ListDistributions`, `cloudfront:GetDistribution`, `cloudfront:ListTagsForResource`,
  `cloudfront:GetResponseHeadersPolicy`, `cloudfront:ListResponseHeadersPolicies`, `cloudfront:GetCachePolicy`,
  `cloudfront:GetOriginRequestPolicy`, `cloudfront:GetFunction`, `cloudfront:DescribeFunction`,
  `lambda:GetFunction`, `lambda:GetFunctionConfiguration`, `lambda:ListVersionsByFunction`; forbidden: + the Lambda
  invoke / update and CloudFront write / test actions above.
* Tests: `infrastructure_api/tests/test_inspection_*.py` (botocore Stubber, no AWS calls). Tests against real AWS are
  marked `aws_live` and are not part of `-m unit`.
