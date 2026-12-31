namespace LibreHardwareMonitor.KernelDriver;

public interface IGigabyteIteController : IHardwareModule
{
    bool TryAcquire(out bool enabled);

    bool TrySetEnabled(bool enabled);

    bool TryRelease();

    /// <summary>
    /// Reads consecutive bytes of the EC's fan areas, starting at <paramref name="address" />.
    /// </summary>
    bool TryRead(ushort address, byte[] buffer);

    /// <summary>
    /// Writes one byte of a fan curve. Only works between <see cref="TryAcquire" /> and <see cref="TryRelease" />.
    /// </summary>
    bool TryWrite(ushort address, byte value);
}
