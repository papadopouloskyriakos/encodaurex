"""Recover stereo QAM under fast common tape-speed variation."""

import numpy as np
from scipy.ndimage import gaussian_filter1d

from wire import p


def shared_phase_estimates(modem, baseband, initial):
    """Use training, pilots and tentative QAM decisions from this row alone."""
    symbols = np.arange(len(modem.fixed))
    train = modem.train[2:-2]
    known = np.r_[train, modem.pilots]
    # Fifteen half-symbol taps from each input can correct intersymbol interference and crosstalk.
    offsets = (symbols[:, None] + np.arange(-7, 8) * 0.5) * modem.sps
    sample = np.arange(len(baseband))
    design = np.concatenate(
        [np.interp(offsets, sample, lane) for lane in baseband.T], axis=1
    )
    design /= np.maximum(np.sqrt(np.mean(abs(design[modem.train]) ** 2, axis=0)), 1e-10)
    prior = np.zeros((design.shape[1], 2), complex)
    phase = np.empty((len(symbols), 2))
    for lane in (0, 1):
        taps = slice(15 * lane, 15 * (lane + 1))
        x = design[train, taps]
        prior[taps, lane] = np.linalg.solve(
            x.conj().T @ x + 0.04 * np.eye(15), x.conj().T @ modem.fixed[train, lane]
        )
        pilot = (design[modem.pilots] @ prior[:, lane]) * modem.fixed[
            modem.pilots, lane
        ].conj()
        phase[:, lane] = np.interp(
            symbols,
            np.r_[train[-1], modem.pilots],
            np.unwrap(np.angle(np.r_[1.0, pilot])),
        )
    predicted = design @ prior
    estimate = modem.fixed.copy()
    estimate[modem.data] = initial
    ridge = 0.1 * np.eye(design.shape[1])
    for iteration in range(9):
        wanted = p.symbols(p.decisions(estimate, 4), 4)
        distance = abs(estimate[modem.data] - wanted[modem.data])
        wanted[known] = modem.fixed[known]
        weight = np.zeros_like(phase)
        weight[modem.data] = np.clip(1 - (distance / 0.43) ** 2, 0.015, 1)
        weight[known] = 3.0
        cross = weight * predicted * np.exp(-1j * phase) * wanted.conj()
        width = 8 if iteration < 2 else 3.2
        power = gaussian_filter1d(weight * abs(wanted) ** 2, width, axis=0)
        gain = gaussian_filter1d(cross, width, axis=0) / np.maximum(power, 1e-12)
        angle = np.angle(gain)
        slow = gaussian_filter1d(angle, 9, axis=0)
        # Preserve the slowly varying phase of each head. Pool fast fluctuations across tracks.
        phase += slow + np.mean(angle - slow, axis=1, keepdims=True)
        amplitude = np.clip(gaussian_filter1d(abs(gain), 5, axis=0), 0.3, 2)
        target = wanted * np.exp(1j * phase) * amplitude
        for lane in (0, 1):
            weighted = design.conj().T * weight[:, lane]
            coef = np.linalg.solve(
                weighted @ design + ridge,
                weighted @ target[:, lane] + 0.1 * prior[:, lane],
            )
            predicted[:, lane] = design @ coef
        estimate = predicted * np.exp(-1j * phase) / amplitude
        if iteration in (1, 4, 8):
            yield estimate[modem.data]
