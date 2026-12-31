// This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
// If a copy of the MPL was not distributed with this file, You can obtain one at http://mozilla.org/MPL/2.0/.
// Copyright (C) LibreHardwareMonitor and Contributors.
// All Rights Reserved.

using System;
using System.Threading;
using LibreHardwareMonitor.KernelDriver;

namespace LibreHardwareMonitor.Hardware.Motherboard.Lpc;

internal sealed class GigabyteController : IGigabyteController
{
    private const int MutexTimeout = 100; // ms

    private readonly IGigabyteIteController _access;
    private readonly bool _restoreEnabled;
    private bool _acquired;
    private bool _disposed;
    private bool _enabled;

    private GigabyteController(IGigabyteIteController access, bool enabled)
    {
        _access = access;
        _enabled = enabled;
        _restoreEnabled = enabled;
        _acquired = true;
    }

    public static bool TryCreate(IGigabyteIteController access, out GigabyteController controller)
    {
        controller = null;

        if (access == null)
        {
            return false;
        }

        bool enabled = false;

        if (!WithEc(() => access.TryAcquire(out enabled)))
        {
            access.Close();
            return false;
        }

        controller = new GigabyteController(access, enabled);
        return true;
    }

    public bool Enable(bool enabled)
    {
        if (_disposed)
        {
            return false;
        }

        if (!_acquired)
        {
            if (!WithEc(() => _access.TryAcquire(out _enabled)))
            {
                return false;
            }

            _acquired = true;
        }

        if (_enabled == enabled)
        {
            return true;
        }

        if (!WithEc(() => _access.TrySetEnabled(enabled)))
        {
            return false;
        }

        Thread.Sleep(500);
        _enabled = enabled;

        return true;
    }

    public bool Read(ushort offset, byte[] buffer)
    {
        return !_disposed && WithEc(() => _access.TryRead(offset, buffer));
    }

    public bool Write(ushort offset, byte value)
    {
        return !_disposed && _acquired && WithEc(() => _access.TryWrite(offset, value));
    }

    public void Restore()
    {
        if (!_acquired || !WithEc(_access.TryRelease))
        {
            return;
        }

        _enabled = _restoreEnabled;
        _acquired = false;
    }

    public void Dispose()
    {
        if (_disposed)
        {
            return;
        }

        Restore();
        _access.Close();
        _disposed = true;
    }

    /// <summary>
    /// The driver can reach the EC through the same ports as <see cref="IT879xEcioPort" />, so it must not come between two steps of a
    /// program that uses them itself.
    /// </summary>
    private static bool WithEc(Func<bool> access)
    {
        if (!Mutexes.WaitGigabyteEcio(MutexTimeout))
        {
            return false;
        }

        try
        {
            return access();
        }
        finally
        {
            Mutexes.ReleaseGigabyteEcio();
        }
    }
}
