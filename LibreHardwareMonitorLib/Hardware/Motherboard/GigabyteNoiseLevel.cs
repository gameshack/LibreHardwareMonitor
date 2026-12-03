// This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
// If a copy of the MPL was not distributed with this file, You can obtain one at http://mozilla.org/MPL/2.0/.
// Copyright (C) LibreHardwareMonitor and Contributors.
// All Rights Reserved.

using System;

namespace LibreHardwareMonitor.Hardware.Motherboard;

/// <summary>
/// Converts the voltage of a Gigabyte NOISE header (noise detection cable) to a noise level in dBA,
/// following Gigabyte Control Center: the microphone is read on VIN3 of the second ITE chip, and the
/// voltage is looked up in a fixed table from 30 to 90 dBA.
/// </summary>
internal static class GigabyteNoiseLevel
{
    /// <summary>The voltage input of the second ITE chip that the NOISE header is connected to.</summary>
    public const int VoltageIndex = 3;

    // At or below this voltage no microphone is connected.
    private const float MinimumVoltage = 0.1f;

    // (voltage, dBA) in ascending order.
    private static readonly (float Voltage, int Level)[] Table =
    [
        (0.24f, 30), (0.27f, 33), (0.32f, 40), (0.34f, 44), (0.36f, 47), (0.38f, 50), (0.40f, 53), (0.43f, 56),
        (0.46f, 60), (0.50f, 62), (0.54f, 65), (0.58f, 68), (0.62f, 70), (0.67f, 71), (0.73f, 72), (0.79f, 73),
        (0.86f, 74), (0.94f, 75), (1.04f, 76), (1.14f, 77), (1.23f, 78), (1.28f, 79), (1.33f, 80), (1.38f, 81),
        (1.43f, 82), (1.49f, 83), (1.54f, 84), (1.60f, 85), (1.62f, 86), (1.65f, 87), (1.68f, 88), (1.71f, 89),
        (1.73f, 90)
    ];

    /// <summary>
    /// Returns the noise level in dBA for the given VIN3 voltage, or <see langword="null" /> if no microphone is connected.
    /// </summary>
    public static float? FromVoltage(float? voltage)
    {
        if (!voltage.HasValue || voltage.Value <= MinimumVoltage)
            return null;

        // Exact match on the voltage rounded to 3 decimals, otherwise the nearest entry (the higher one on a tie).
        float rounded = (float)Math.Round(voltage.Value, 3, MidpointRounding.AwayFromZero);
        int level = 0;
        float distance = float.MaxValue;
        foreach ((float tableVoltage, int tableLevel) in Table)
        {
            if (tableVoltage == rounded)
                return tableLevel;

            float d = Math.Abs(tableVoltage - voltage.Value);
            if (d <= distance)
            {
                distance = d;
                level = tableLevel;
            }
        }

        return level;
    }
}
