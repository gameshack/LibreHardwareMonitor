// This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
// If a copy of the MPL was not distributed with this file, You can obtain one at http://mozilla.org/MPL/2.0/.
// Copyright (C) Blacktempel.
// Partial copyright (C) LibreHardwareMonitor and Contributors.
// All Rights Reserved.

using System;
using BlackSharp.Driver.Devices;

namespace LibreHardwareMonitor.KernelDriver.Hawk;

internal sealed class GigabyteIteController : IGigabyteIteController
{
    private const int MaximumReadLength = 64;

    private readonly DeviceHost _deviceHost;
    private bool _acquired;

    public GigabyteIteController(DeviceHost deviceHost)
    {
        _deviceHost = deviceHost;
    }

    public bool TryAcquire(out bool enabled)
    {
        enabled = false;

        if (!_deviceHost.TryGet(out DriverDevice driver) || !driver.TryAcquireGigabyteIteController(out enabled, out _))
        {
            return false;
        }

        _acquired = true;
        return true;
    }

    public bool TrySetEnabled(bool enabled)
    {
        return _acquired &&
               _deviceHost.TryGet(out DriverDevice driver) &&
               driver.TrySetGigabyteIteControllerEnabled(enabled, out _);
    }

    public bool TryRelease()
    {
        if (!_acquired)
        {
            return true;
        }

        if (!_deviceHost.TryGet(out DriverDevice driver) || !driver.TryReleaseGigabyteIteController(out _))
        {
            return false;
        }

        _acquired = false;
        return true;
    }

    public bool TryRead(ushort address, byte[] buffer)
    {
        if (!_deviceHost.TryGet(out DriverDevice driver))
        {
            return false;
        }

        for (int offset = 0; offset < buffer.Length; offset += MaximumReadLength)
        {
            byte[] part = new byte[Math.Min(MaximumReadLength, buffer.Length - offset)];

            if (!driver.TryReadGigabyteIteMemory((ushort)(address + offset), part, out _))
            {
                return false;
            }

            part.CopyTo(buffer, offset);
        }

        return true;
    }

    public bool TryWrite(ushort address, byte value)
    {
        return _acquired &&
               _deviceHost.TryGet(out DriverDevice driver) &&
               driver.TryWriteGigabyteIteMemory(address, value, out _);
    }

    public void Close()
    {
        TryRelease();
    }

    public void Dispose() => Close();
}
