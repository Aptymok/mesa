from pathlib import Path

import aws_cdk as cdk
from aws_cdk import (
    Duration,
    RemovalPolicy,
    Stack,
    CfnOutput,
    aws_apigateway as apigateway,
    aws_cognito as cognito,
    aws_dynamodb as dynamodb,
    aws_events as events,
    aws_events_targets as targets,
    aws_lambda as lambda_,
    aws_iam as iam,
    aws_secretsmanager as secretsmanager,
    aws_s3 as s3,
)
from constructs import Construct


class MesaStack(Stack):
    """AWS foundation for MESA API, Cognito identity, and signed Pey webhooks."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        web_origins = [
            "https://mesa-zeta-six.vercel.app",
            "https://mesa-jmarin-1113.vercel.app",
        ]
        web_callback_urls = [f"{origin}/operations.html" for origin in web_origins]

        table = dynamodb.Table(
            self,
            "OperationEvents",
            table_name="mesa-operation-events",
            partition_key=dynamodb.Attribute(
                name="operation_id", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(
                name="record_key", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            removal_policy=RemovalPolicy.RETAIN,
        )

        table.add_global_secondary_index(
            index_name="NeedSearchDeadlineIndex",
            partition_key=dynamodb.Attribute(
                name="search_due_partition", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(
                name="search_deadline_at", type=dynamodb.AttributeType.STRING
            ),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        table.add_global_secondary_index(
            index_name="NeedOwnerIndex",
            partition_key=dynamodb.Attribute(
                name="need_owner_actor_id", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(
                name="created_at", type=dynamodb.AttributeType.STRING
            ),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        # Email verification establishes a participant account, not legal KYC.
        # Merchant-owner group membership and merchant_id are assigned by an administrator.
        user_pool = cognito.UserPool(
            self,
            "MesaParticipants",
            user_pool_name="mesa-participants",
            self_sign_up_enabled=True,
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True),
            ),
            custom_attributes={
                "merchant_id": cognito.StringAttribute(mutable=True),
            },
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_digits=True,
                require_lowercase=True,
                require_uppercase=True,
                require_symbols=True,
            ),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            removal_policy=RemovalPolicy.RETAIN,
            deletion_protection=True,
        )
        user_pool.add_group("BuyersGroup", group_name="buyers")
        user_pool.add_group("MerchantOwnersGroup", group_name="merchant_owners")
        user_pool.add_domain(
            "MesaHostedUiDomain",
            cognito_domain=cognito.CognitoDomainOptions(
                domain_prefix="mesa-participants-aptymok-2026"
            ),
        )

        user_pool_client = user_pool.add_client(
            "MesaWebClient",
            user_pool_client_name="mesa-web-client",
            generate_secret=False,
            auth_flows=cognito.AuthFlow(user_srp=True, user_password=True),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL],
                callback_urls=web_callback_urls,
                logout_urls=web_callback_urls,
            ),
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            prevent_user_existence_errors=True,
            enable_token_revocation=True,
            access_token_validity=Duration.hours(1),
            id_token_validity=Duration.hours(1),
            refresh_token_validity=Duration.days(30),
            read_attributes=(
                cognito.ClientAttributes()
                .with_standard_attributes(email=True, email_verified=True)
                .with_custom_attributes("merchant_id")
            ),
            write_attributes=cognito.ClientAttributes().with_standard_attributes(email=True),
        )
        authorizer = apigateway.CognitoUserPoolsAuthorizer(
            self,
            "MesaCognitoAuthorizer",
            cognito_user_pools=[user_pool],
        )

        # Create these two secrets manually in Secrets Manager before enabling
        # payment processing. Their values are never stored in source or CDK context.
        shopify_app_credentials = secretsmanager.Secret.from_secret_name_v2(
            self, "ShopifyAppCredentials", "mesa/shopify/app-credentials"
        )
        pey_api_key = secretsmanager.Secret.from_secret_name_v2(
            self, "PeyApiKey", "mesa/pey/api-key"
        )
        pey_webhook_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "PeyWebhookSecret", "mesa/pey/webhook-secret"
        )
        model_gateway_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "MesaModelGatewayCredentials", "mesa/model-gateway/credentials"
        )

        evidence_bucket = s3.Bucket(
            self,
            "MesaEvidenceVault",
            encryption=s3.BucketEncryption.S3_MANAGED,
            versioned=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            object_lock_enabled=True,
            object_lock_default_retention=s3.ObjectLockRetention.governance(Duration.days(365)),
            removal_policy=RemovalPolicy.RETAIN,
        )

        source_root = Path(__file__).resolve().parents[1] / "src"
        api_function = lambda_.Function(
            self,
            "MesaApi",
            function_name="mesa-api",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="mesa.api.handler",
            code=lambda_.Code.from_asset(str(source_root)),
            timeout=Duration.seconds(25),
            memory_size=256,
            environment={
                "MESA_EVENTS_TABLE": table.table_name,
                "MESA_READINESS": "incomplete",
                "MESA_WEB_ORIGINS": ",".join(web_origins),
                "MESA_EVIDENCE_BUCKET": evidence_bucket.bucket_name,
                "MESA_MODEL_GATEWAY_SECRET_ARN": model_gateway_secret.secret_arn,
                "PEY_API_KEY_SECRET_ARN": pey_api_key.secret_arn,
                "PEY_WEBHOOK_SECRET_ARN": pey_webhook_secret.secret_arn,
            },
        )
        table.grant_read_write_data(api_function)
        evidence_bucket.grant_read_write(api_function)

        deadline_monitor = lambda_.Function(
            self,
            "MesaRedSearchDeadlineMonitor",
            function_name="mesa-red-search-deadline-monitor",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="mesa.needs_scheduler.handler",
            code=lambda_.Code.from_asset(str(source_root)),
            timeout=Duration.seconds(60),
            memory_size=256,
            environment={
                "MESA_EVENTS_TABLE": table.table_name,
                "PEY_API_KEY_SECRET_ARN": pey_api_key.secret_arn,
            },
        )
        table.grant_read_write_data(deadline_monitor)
        pey_api_key.grant_read(deadline_monitor)
        deadline_monitor.add_to_role_policy(iam.PolicyStatement(
            actions=["secretsmanager:GetSecretValue"],
            resources=[Stack.of(self).format_arn(
                service="secretsmanager", resource="secret",
                resource_name="mesa/merchants/*/pey/primary",
                arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
            )],
        ))
        events.Rule(
            self,
            "MesaRedSearchDeadlineSchedule",
            schedule=events.Schedule.rate(Duration.minutes(1)),
            targets=[targets.LambdaFunction(deadline_monitor)],
            description="Detect and record expired RED need-search deadlines.",
        )

        shopify_app_credentials.grant_read(api_function)
        pey_api_key.grant_read(api_function)
        pey_webhook_secret.grant_read(api_function)
        model_gateway_secret.grant_read(api_function)
        api_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:CreateSecret"],
                resources=["*"],
                conditions={"StringLike": {"secretsmanager:Name": "mesa/merchants/*"}},
            )
        )
        api_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:TagResource"],
                resources=[
                    Stack.of(self).format_arn(
                        service="secretsmanager", resource="secret",
                        resource_name="mesa/merchants/*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )
        api_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:PutSecretValue", "secretsmanager:DescribeSecret"],
                resources=[
                    Stack.of(self).format_arn(
                        service="secretsmanager", resource="secret",
                        resource_name="mesa/merchants/*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    )
                ],
            )
        )
        # Merchant store credentials are provisioned out-of-band per verified merchant.
        # The API can read only secrets under the MESA merchant connection namespace.
        api_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[
                    Stack.of(self).format_arn(
                        service="secretsmanager",
                        resource="secret",
                        resource_name="mesa/merchants/*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    ),
                    Stack.of(self).format_arn(
                        service="secretsmanager",
                        resource="secret",
                        resource_name="mesa/mcp/*",
                        arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME,
                    ),
                ],
            )
        )

        api = apigateway.RestApi(
            self,
            "MesaHttpApi",
            rest_api_name="mesa-api",
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=web_origins,
                allow_methods=apigateway.Cors.ALL_METHODS,
                allow_headers=["Accept", "Authorization", "Content-Type"],
                max_age=Duration.hours(1),
            ),
            deploy_options=apigateway.StageOptions(
                stage_name="v1",
                throttling_rate_limit=10,
                throttling_burst_limit=20,
            ),
            cloud_watch_role=True,
        )
        integration = apigateway.LambdaIntegration(
            api_function,
            scope_permission_to_method=False,
        )
        api.root.add_resource("health").add_method("GET", integration)

        # Participant-scoped credentials are saved only on explicit owner connection.
        api_function.add_to_role_policy(iam.PolicyStatement(
            actions=["secretsmanager:CreateSecret"], resources=["*"],
            conditions={"StringLike": {"secretsmanager:Name": "mesa/personal/*/pey"}},
        ))
        api_function.add_to_role_policy(iam.PolicyStatement(
            actions=["secretsmanager:GetSecretValue"],
            resources=[Stack.of(self).format_arn(service="secretsmanager", resource="secret",
                resource_name="mesa/personal/*/pey-*", arn_format=cdk.ArnFormat.COLON_RESOURCE_NAME)],
        ))
        personal = api.root.add_resource("personal-payments")
        for method in ("GET", "POST"):
            personal.add_method(method, integration, authorizer=authorizer,
                                authorization_type=apigateway.AuthorizationType.COGNITO)
        for action in ("verify-account", "reconcile", "request-access", "connect-account"):
            personal.add_resource(action).add_method("POST", integration, authorizer=authorizer,
                                authorization_type=apigateway.AuthorizationType.COGNITO)

        profile = api.root.add_resource("profile")
        for method in ("GET", "PUT"):
            profile.add_method(method, integration, authorizer=authorizer,
                               authorization_type=apigateway.AuthorizationType.COGNITO)
        api.root.add_resource("merchant-sales").add_method(
            "GET", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        observatory = api.root.add_resource("observatory")
        observatory.add_method(
            "GET", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        public_evidence = api.root.add_resource("public").add_resource("evidence")
        public_reference = public_evidence.add_resource("{reference}")
        public_reference.add_method("GET", integration)
        public_reference.add_resource("revoke").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        webhooks = api.root.add_resource("webhooks")
        webhooks.add_resource("pey").add_method("POST", integration)
        webhooks.add_resource("shopify").add_method("POST", integration)
        webhooks.add_resource("woocommerce").add_method("POST", integration)

        catalog = api.root.add_resource("catalog")
        catalog.add_resource("search").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        needs = api.root.add_resource("needs")
        needs.add_method(
            "GET",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        needs.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        need = needs.add_resource("{needId}")
        need.add_resource("criticality").add_method(
            "PATCH",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        need.add_resource("passport").add_method(
            "GET",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        need.add_resource("coordinate").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        need.add_resource("completion").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        need.add_resource("search-result").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        connectors = api.root.add_resource("connectors")
        connectors.add_resource("discover").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        connectors.add_method(
            "GET",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        connectors.add_resource("verify").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        connectors.add_resource("revoke").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        connectors.add_resource("credentials").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        connectors.add_resource("store").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        shopify_connector = connectors.add_resource("shopify")
        shopify_connector.add_resource("callback").add_method("GET", integration)
        mcp_connector = connectors.add_resource("mcp")
        mcp_connector.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        mcp_connector.add_resource("handshake").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        mcp_connector.add_resource("call").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        operations = api.root.add_resource("operations")
        operations.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        operation = operations.add_resource("{operationId}")
        passport = operation.add_resource("passport")
        passport.add_method(
            "GET",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        fulfillment = operation.add_resource("fulfillment")
        fulfillment.add_resource("execute").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        fulfillment.add_resource("{fulfillmentId}").add_resource("confirm").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        operation.add_resource("public-evidence").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        evidence = operation.add_resource("evidence")
        evidence.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        evidence.add_resource("{evidenceId}").add_method(
            "GET",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        operation.add_resource("agent-runs").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        operation.add_resource("catalog-assessments").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        offers = operation.add_resource("offers")
        offers.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        offer = offers.add_resource("{offerId}")
        authorizations = offer.add_resource("authorizations")
        authorizations.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        authorization = operation.add_resource("authorizations").add_resource("{authorizationId}")
        authorization.add_resource("revocations").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        operation.add_resource("payment-qr").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        merchants = api.root.add_resource("merchants")
        merchant = merchants.add_resource("{merchantId}")
        merchant_consents = merchant.add_resource("payment-account-consents")
        merchant_consents.add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        merchant.add_resource("shopify").add_resource("install").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        merchant_write_consents = merchant.add_resource("write-consents")
        merchant_write_consents.add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        merchant_write_consent = merchant_write_consents.add_resource("{consentId}")
        merchant_write_consent.add_resource("revocations").add_method(
            "POST", integration, authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )
        merchant_consent = merchant_consents.add_resource("{consentId}")
        merchant_consent.add_resource("revocations").add_method(
            "POST",
            integration,
            authorizer=authorizer,
            authorization_type=apigateway.AuthorizationType.COGNITO,
        )

        CfnOutput(self, "MesaApiUrl", value=api.url)
        CfnOutput(self, "MesaEventsTableName", value=table.table_name)
        CfnOutput(self, "MesaUserPoolId", value=user_pool.user_pool_id)
        CfnOutput(self, "MesaUserPoolClientId", value=user_pool_client.user_pool_client_id)
        CfnOutput(
            self, "MesaCognitoHostedUiUrl",
            value=f"https://mesa-participants-aptymok-2026.auth.{Stack.of(self).region}.amazoncognito.com",
        )
