#!/usr/bin/env python3
import aws_cdk as cdk

from mesa_stack import MesaStack

app = cdk.App()
MesaStack(app, "MesaStack")
app.synth()
