from pathlib import Path

import aws_cdk as cdk
from aws_cdk import (
    Duration,
    RemovalPolicy,
    Stack,
    CfnOutput,
    aws_apigateway as apigateway,
    aws_dynamodb as dynamodb,
    aws_lambda as lambda_,
    aws_secretsmanager as secretsmanager,
)
from constructs import Construct


class MesaStack(Stack):
    """AWS foundation for the MESA API and signed Pey webhook intake."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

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
            point_in_time_recovery=True,
            removal_policy=RemovalPolicy.RETAIN,
        )

        # Create these two secrets manually in Secrets Manager before enabling
        # payment processing. Their values are never stored in source or CDK context.
        pey_api_key = secretsmanager.Secret.from_secret_name_v2(
            self, "PeyApiKey", "mesa/pey/api-key"
        )
        pey_webhook_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "PeyWebhookSecret", "mesa/pey/webhook-secret"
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
            timeout=Duration.seconds(20),
            memory_size=256,
            environment={
                "MESA_EVENTS_TABLE": table.table_name,
                "MESA_READINESS": "incomplete",
                "PEY_API_KEY_SECRET_ARN": pey_api_key.secret_arn,
                "PEY_WEBHOOK_SECRET_ARN": pey_webhook_secret.secret_arn,
            },
        )
        table.grant_read_write_data(api_function)
        pey_api_key.grant_read(api_function)
        pey_webhook_secret.grant_read(api_function)

        api = apigateway.RestApi(
            self,
            "MesaHttpApi",
            rest_api_name="mesa-api",
            deploy_options=apigateway.StageOptions(
                stage_name="v1",
                throttling_rate_limit=10,
                throttling_burst_limit=20,
            ),
            cloud_watch_role=True,
        )
        integration = apigateway.LambdaIntegration(api_function)
        api.root.add_resource("health").add_method("GET", integration)
        webhooks = api.root.add_resource("webhooks")
        webhooks.add_resource("pey").add_method("POST", integration)

        CfnOutput(self, "MesaApiUrl", value=api.url)
        CfnOutput(self, "MesaEventsTableName", value=table.table_name)
