"""Drive providers and subscribers with deterministic virtual time."""

from __future__ import annotations

from avui.data import ProviderConfig, ProviderManager, Sample, StaticProvider, TimerProvider
from avui.runtime import Application, VirtualClock


def main() -> None:
    clock = VirtualClock()
    application = Application("provider-example", clock)
    providers = ProviderManager(application)
    providers.add(StaticProvider(ProviderConfig("identity"), {"service": "avui"}))
    providers.add(TimerProvider(ProviderConfig("ticks", interval_ms=250)))

    received: list[tuple[str, Sample]] = []
    providers.subscribe("identity", lambda sample: received.append(("identity", sample)))
    providers.subscribe("ticks", lambda sample: received.append(("ticks", sample)))
    providers.start_all()
    application.drain(4096)

    for instant in (250, 500, 750):
        clock.set(instant)
        application.drain(4096)

    for provider_id, sample in received:
        print(
            f"{provider_id:8} seq={sample.sequence} "
            f"at={sample.timestamp_ms:3} value={sample.value}"
        )

    providers.stop_all()
    application.drain(4096)


if __name__ == "__main__":
    main()
