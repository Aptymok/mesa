#!/usr/bin/env python3
import aws_cdk as cdk
from pathlib import Path

from mesa_stack import MesaStack

app = cdk.App(outdir=str(Path(__file__).resolve().parent / "cdk.out"))
MesaStack(app, "MesaStack")
app.synth()
