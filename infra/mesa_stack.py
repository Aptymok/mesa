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
)
from constructs import Construct


class MesaStack(Stack):
    """Initial AWS foundation: API Gateway, Python Lambda, and durable event table."""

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

        source_root = Path(__file__).resolve().parents[1] / "src"
        api_function = lambda_.Function(
            self,
            "MesaApi",
            function_name="mesa-api",
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="mesa.api.handler",
            code=lambda_.Code.from_asset(str(source_root)),
            timeout=Duration.seconds(10),
            memory_size=256,
            environment={
                "MESA_EVENTS_TABLE": table.table_name,
                "MESA_READINESS": "incomplete",
            },
        )
        table.grant_read_write_data(api_function)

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
        health = api.root.add_resource("health")
        health.add_method("GET", apigateway.LambdaIntegration(api_function))

        CfnOutput(self, "MesaApiUrl", value=api.url)
        CfnOutput(self, "MesaEventsTableName", value=table.table_name)
