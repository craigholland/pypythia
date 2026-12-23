"""Own executor lifecycle outside the application and adapt workers to native results."""

import threading
from pathlib import Path

from backend.domain.capacity import Capacity, RecoveryStatus
from backend.domain.diagnostic import Diagnostic, Grant, Receipt
from backend.domain.errors import Draining
from backend.workers.launch import registry
from backend.workers.processes import Observe, Pool, Provider, ignore


class Host:
    """Serialize lifecycle changes without blocking health or dispatch on replacement."""

    def __init__(
        self,
        dataset: str,
        location: Path,
        enabled: bool,
        configured: object,
        memory_mib: int,
        observe: Observe = ignore,
    ):
        """Build the configured pool and provider without launching child processes."""
        self.enabled = enabled
        definition = registry(enabled, configured, memory_mib)
        self.registry = definition.types
        self.pool = Pool(dataset, location, definition, observe)
        self.provider = Provider(dataset, definition, observe)
        self.gpu_types = tuple(k for k in self.pool.commands if self.registry[k].gpu)
        # Only pool lifecycle writers serialize. Health and submissions never
        # need this lock, even while a process starts or drains its pipe.
        self.maintenance = threading.Lock()
        self.draining = False

    @property
    def grant(self) -> Grant | None:
        """Expose the live grant without disclosing provider credentials."""
        session = self.provider.active
        return session.grant if session else None

    def capacity(self) -> Capacity:
        """Snapshot process IDs, replacement delays and negotiated provider features."""
        pids, issues = self.pool.inventory()
        features = self.provider.features
        available = frozenset(
            k for k in pids if pids[k] and (not self.registry[k].provider or k in features)
        )
        return Capacity(
            cpu_pids=tuple(pids.get("cpu", ())),
            gpu_pid=pids["gpu"][0] if pids.get("gpu") else 0,
            gpu_enabled=any(k in pids for k in self.gpu_types),
            gpu_configured=bool(self.gpu_types),
            recovery=tuple(RecoveryStatus(*issue) for issue in issues),
            provider_enabled=self.enabled,
            provider_status=self.provider.reason,
            features=features,
            workers=tuple(self.registry.values()),
            available=available,
        )

    def compute(self, task: Diagnostic) -> Receipt:
        """Reserve one matching worker and map its completed exchange to a native result."""
        return Receipt(*self.pool.compute(task.executor, task.key, task.input_ref))

    def start(self, count: int):
        """Start the requested CPUs and negotiate any required provider before serving."""
        if not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("Configure one to four CPU workers")
        for _ in range(count):
            self.pool.add("cpu")
        if self.enabled:
            self.pool.add(
                *(k for k, spec in self.registry.items() if spec.provider and not spec.gpu)
            )
            self.provider.start()

    def poll(self):
        """Advance provider and worker recovery for this supervisory tick."""
        if self.enabled:
            self.provider.poll()
        with self.maintenance:
            self.pool.reconcile()

    def close(self):
        """Drain workers and provider, including partial starts."""
        self.draining = True
        with self.maintenance:
            self.pool.close()
            self.provider.close()

    def set_gpu(self, enabled: bool):
        """Change GPU targets atomically with respect to maintenance and shutdown."""
        with self.maintenance:
            if self.draining:
                raise Draining("Draining")
            active = any(k in self.pool.targets for k in self.gpu_types)
            if enabled and not active:
                try:
                    if not self.gpu_types:
                        raise ValueError("No GPU worker configured")
                    self.pool.add(*self.gpu_types)
                except KeyError, ValueError, OSError:
                    raise ValueError(
                        "Check GPU worker commands, PYPYTHIA_GPU_PYTHON and CUDA"
                    ) from None
            elif not enabled and active:
                self.pool.disable(*self.gpu_types)
