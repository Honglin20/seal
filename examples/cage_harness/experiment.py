"""Small matched CPU experiment; the CAGE implementation is copied separately.

The oracle is per-tensor symmetric INT8 fake quantization of weights and bias.
Activations remain FP32. This is not the upstream BFP8 training pipeline.
"""

from __future__ import annotations

import copy

import torch
from torch import nn
from torch.nn import functional as F

from seal import Metric

from ._seal import track
from .cage_core import CAGE


def int8_oracle(parameter):
    value = parameter.detach()
    maximum = value.abs().max()
    if float(maximum) == 0:
        return value.clone()
    scale = maximum / 127
    return (value / scale).round().clamp(-127, 127) * scale


def fixture(seed):
    torch.manual_seed(seed)
    generator = torch.Generator().manual_seed(seed + 10000)
    teacher = torch.randn(17, 33, generator=generator) / 4
    x = torch.randn(256, 33, generator=generator)
    validation = torch.randn(128, 33, generator=generator)
    target = F.linear(x, teacher)
    validation_target = F.linear(validation, teacher)
    return nn.Linear(33, 17), (x, target, validation, validation_target)


@track("optimizer.cage.step")
def correct_step(cage, optimizer):
    cage.correct(optimizer)


def train(initial, data, *, steps, learning_rate, cage_class=None, tracked=True):
    model = copy.deepcopy(initial)
    optimizer = torch.optim.SGD(model.parameters(), lr=learning_rate)
    cage = cage_class({"lambda_base": 10.0}, oracle=int8_oracle) if cage_class else None
    total_applied, max_correction = 0, 0.0
    for _ in range(steps):
        optimizer.zero_grad()
        F.mse_loss(model(data[0]), data[1]).backward()
        optimizer.step()
        if cage is not None:
            before = [parameter.detach().clone() for parameter in model.parameters()]
            if tracked:
                correct_step(cage, optimizer)
            else:
                cage.correct(optimizer)
            total_applied += cage.last_stats["applied"]
            max_correction = max(
                max_correction,
                *(
                    float((p.detach() - previous).abs().max())
                    for p, previous in zip(model.parameters(), before)
                ),
            )
    if cage is not None:
        assert total_applied > 0 and max_correction > 0, "CAGE must actually correct parameters"
    return model, {
        "corrected_parameters": total_applied,
        "max_correction": max_correction,
        "last_stats": dict(cage.last_stats) if cage else None,
    }


def measurements(model, data):
    with torch.no_grad():
        loss = float(F.mse_loss(model(data[2]), data[3]))
        quantized_loss = float(
            F.mse_loss(
                F.linear(data[2], int8_oracle(model.weight), int8_oracle(model.bias)), data[3]
            )
        )
        residual = sum(float((p - int8_oracle(p)).square().sum()) for p in model.parameters())
        residual /= sum(p.numel() for p in model.parameters())
    return {"loss": loss, "quantized_loss": quantized_loss, "quantization_mse": residual}


METRICS = {
    "baseline_loss": Metric(label="Baseline validation loss", unit="MSE", direction="min"),
    "cage_loss": Metric(
        label="CAGE validation loss", unit="MSE", direction="min", baseline="baseline_loss"
    ),
    "baseline_quantized_loss": Metric(
        label="Baseline INT8 validation loss", unit="MSE", direction="min"
    ),
    "cage_quantized_loss": Metric(
        label="CAGE INT8 validation loss",
        unit="MSE",
        direction="min",
        baseline="baseline_quantized_loss",
    ),
    "baseline_quantization_mse": Metric(
        label="Baseline quantization residual", unit="MSE", direction="min"
    ),
    "cage_quantization_mse": Metric(
        label="CAGE quantization residual",
        unit="MSE",
        direction="min",
        baseline="baseline_quantization_mse",
    ),
    "corrected_parameters": Metric(label="Parameters corrected", unit="parameter tensors"),
    "max_correction": Metric(label="Maximum parameter correction", unit="absolute value"),
}
CONDITIONS = ("seed", "workload", "steps", "learning_rate", "oracle", "device", "dtype")


@track("optimizer.evaluate", results=METRICS, tags=CONDITIONS, comparison_keys=CONDITIONS)
def evaluate(
    *,
    seed,
    workload="linear-regression-v1",
    steps=40,
    learning_rate=0.03,
    oracle="symmetric-int8-per-tensor-v1",
    device="cpu",
    dtype="float32",
):
    if (workload, oracle, device, dtype) != (
        "linear-regression-v1",
        "symmetric-int8-per-tensor-v1",
        "cpu",
        "float32",
    ):
        raise ValueError("this local experiment only implements its explicitly declared protocol")
    initial, data = fixture(seed)
    baseline, _ = train(initial, data, steps=steps, learning_rate=learning_rate)
    corrected, stats = train(
        initial, data, steps=steps, learning_rate=learning_rate, cage_class=CAGE
    )
    return {
        **{"baseline_" + name: value for name, value in measurements(baseline, data).items()},
        **{"cage_" + name: value for name, value in measurements(corrected, data).items()},
        "corrected_parameters": stats["corrected_parameters"],
        "max_correction": stats["max_correction"],
    }
