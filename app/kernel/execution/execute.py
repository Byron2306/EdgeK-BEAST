"""
EdgeK BEAST Gateway - Execute Phase of PREC Cycle
Responsible for routing the governed request to the appropriate provider/model
"""

import os
import json
import hashlib
import httpx
import asyncio
from typing import Awaitable, Callable, Dict, Any, Optional
from dataclasses import asdict
import logging
from pathlib import Path
from datetime import datetime, timezone

from app.kernel.compute.perceive import EdgeKIR, ProviderType
from app.kernel.governance.reason import GovernanceDecision, GovernanceResult
from app.kernel.adapters.providers import ProviderFactory, OpenAIProvider, AnthropicProvider
from app.kernel.governance.runtime import runtime_governor
from app.kernel.compute.compute_plane import get_compute_plane
from app.kernel.compute.streaming_interceptor import StreamingComputeInterceptor, StreamingInterceptionEngine
from app.kernel.storage.durable_inference_storage import DurableInferenceStorage
from app.kernel.compute.adaptive_dispatcher import AdaptiveDispatcher
from app.kernel.compute.adaptive_router import record_dispatch_proposal
from app.kernel.compute.crystal_runtime_boundary import CrystalRuntimeBoundary
from app.kernel.compute.integration_harness import BeastHarnessRequest
from app.kernel.registry.provider_registry import ProviderRegistry
from app.kernel.local.ollama_kv_manager import OllamaKVManager
from app.kernel.compute.forge_kv_coordinator import ForgeKVCoordinator, ForgeKVRequest
from app.kernel.compute.residual_candidate import ResidualCandidate
from app.kernel.compute.residual_compute_governor import ResidualComputeGovernor, ResidualComputeRequest
from app.kernel.compute.residual_contracts import (
    ApplicabilityState,
    ResidualAuthority,
    ResidualRoute,
    VerificationState,
)

logger = logging.getLogger(__name__)

compute_plane = get_compute_plane()
compute_interceptor = compute_plane
streaming_compute_interceptor = compute_plane.streaming_interceptor


class Executor:
    """Executes the governed request by routing to appropriate provider"""
    
    def __init__(self):
        self.http_client = httpx.AsyncClient(timeout=120.0)
        self._providers = {}
        self.dispatcher = AdaptiveDispatcher()
        self.crystal_runtime_boundary = CrystalRuntimeBoundary()
        self.integration_harness = None
        # Kept process-local on purpose.  Ollama context arrays are
        # engine-native continuation state, never portable BEAST raw KV.
        self._ollama_context_manager: Optional[OllamaKVManager] = None
        self._ollama_context_base_url = ""
        self.sensorium = None
        # Phase 5: Forge KV Coordinator for engine-native KV reuse
        self._forge_kv_coordinator: Optional[ForgeKVCoordinator] = None
        self.crystallis_bridge = None  # default-ON UniversalCrystallisBridge (plane='execute')

    def bind_runtime_services(self, *, crystal_gateway=None, integration_harness=None, sensorium=None, forge_kv_coordinator=None) -> None:
        """Bind the process-wide governed services used by live gateway routes.

        The executor is imported before the application composition root.  This
        late binding makes provider execution use the same durable reuse,
        KV-transport, trace, and promotion services exposed by the gateway,
        instead of silently creating a parallel crystal-runtime state root.
        """
        if crystal_gateway is not None:
            self.crystal_runtime_boundary.gateway = crystal_gateway
        if integration_harness is not None:
            self.integration_harness = integration_harness
        if sensorium is not None:
            self.sensorium = sensorium
        if forge_kv_coordinator is not None:
            self._forge_kv_coordinator = forge_kv_coordinator
    
    def _get_provider(self, provider_type: ProviderType):
        """Get or create a provider instance"""
        if provider_type not in self._providers:
            self._providers[provider_type] = ProviderFactory.create(provider_type)
        return self._providers[provider_type]
    
    async def execute(self, ir: EdgeKIR, governance_result: GovernanceResult) -> Dict[str, Any]:
        """
        Execute the request by routing to the appropriate provider
        
        Args:
            ir: The EdgeK Internal Representation (possibly modified by governance)
            governance_result: Result from the reasoning phase
            
        Returns:
            Dict[str, Any]: The provider's response
        """
        # If governance denied the request, return an error response
        if governance_result.decision == GovernanceDecision.DENY:
            return self._create_error_response(
                "REQUEST_DENIED", 
                governance_result.reason,
                status_code=403
            )
        
        # Determine the target provider
        provider_type = self._determine_provider_type(ir)
        
        # D9 Unified Adaptive Router (IEI v0.9 §7.12.1, Table 15): the dispatcher result is recorded as a
        # proposal-only RouteDecision. Routing never rewrites the model/provider or grants execution.
        adaptive_route = await self.dispatcher.route(ir)
        route_decision = record_dispatch_proposal(ir, adaptive_route)
        if adaptive_route:
            logger.info("Adaptive route proposal recorded: %s", route_decision.route.value)

        provider_name = "google" if provider_type == ProviderType.GEMINI else provider_type.value
        meta = dict(getattr(ir, "metadata", None) or {})
        approval_req = bool(
            getattr(governance_result, "decision", None) == getattr(GovernanceDecision, "REQUIRE_APPROVAL", None)
            or meta.get("approval_required")
            or meta.get("requires_approval")
        )
        side_fx = bool(meta.get("has_external_side_effects") or meta.get("side_effect"))
        from app.kernel.crystallis import reference as cryst_ref
        from app.kernel.crystallis.host_obligations import extract_canonical_with_witness
        from app.kernel.crystallis.universal_bridge import get_universal_crystallis_bridge
        bridge = self.crystallis_bridge or get_universal_crystallis_bridge()
        self.crystallis_bridge = bridge
        exec_idem_key = f"exec:{getattr(ir, 'request_id', None) or id(ir)}"
        canonical_in, transfer_witness, canonicalizable, _canon_reason = extract_canonical_with_witness(ir, provider_name)
        _ledger_obj = getattr(compute_interceptor, "ledger", None)
        _ledger_scope = (str(getattr(_ledger_obj, "db_path", "default")),)

        # Approval-gated requests NEVER enter Crystallis reuse or native displacement.
        if approval_req:
            return self._create_error_response("APPROVAL_REQUIRED", "Execution requires explicit approval", status_code=202)

        # Native C11 kernel displacement (OP_INT64_DOT_BLOCK / OP_BYTE_LANE_PROJECT) directly via libcrystallis.so evaluate()
        det_work = meta.get("deterministic_work") if isinstance(meta.get("deterministic_work"), dict) else {}
        native_spec = meta.get("crystallis_native_kernel") if isinstance(meta.get("crystallis_native_kernel"), dict) else None
        if native_spec is None and isinstance(det_work.get("crystallis_native_kernel"), dict):
            native_spec = det_work.get("crystallis_native_kernel")
        if native_spec is not None and not side_fx:
            raw_op = native_spec.get("op_id", native_spec.get("op"))
            if raw_op in ("int64_dot_block", cryst_ref.OP_INT64_DOT_BLOCK):
                op_id = cryst_ref.OP_INT64_DOT_BLOCK
            elif raw_op in ("byte_lane_project", cryst_ref.OP_BYTE_LANE_PROJECT):
                op_id = cryst_ref.OP_BYTE_LANE_PROJECT
            else:
                op_id = None
            if op_id is not None:
                raw_out, cryst_rcpt = bridge.execute_native_kernel(
                    plane="execute",
                    op_id=op_id,
                    rows=int(native_spec["rows"]),
                    cols=int(native_spec["cols"]),
                    in_a=bytes(native_spec["in_a"]),
                    in_b=bytes(native_spec["in_b"]) if native_spec.get("in_b") is not None else None,
                    lane=int(native_spec.get("lane", 0)),
                    idempotency_key=exec_idem_key,
                    denied=False,
                    approval_required=False,
                    has_external_side_effects=False,
                    ledger=getattr(compute_interceptor, "ledger", None),
                    precomputed_input_sha256=meta.get("precomputed_input_sha256"),
                    precomputed_identity_key=meta.get("precomputed_identity_key"),
                )
                return {
                    "id": f"crystallis-native-{cryst_rcpt.temporal_key[:16]}",
                    "object": "crystallis.native.result",
                    "model": getattr(ir, "model", ""),
                    "out_bytes_hex": raw_out.hex() if raw_out is not None else "",
                    "out_bytes_len": len(raw_out) if raw_out is not None else 0,
                    "crystallis_universal": cryst_rcpt.to_dict(),
                    "edgek_runtime": {
                        "attempt_id": "",
                        "provider": "crystallis_native_c11",
                        "timeout_seconds": 0,
                    },
                }

        # EARLY COMPUTATIONAL DISPLACEMENT: check MEMORIA IMMORTALIS warm crystal BEFORE
        # compute_interceptor.begin() / Python schema validation so warm hits run 0 Python schema calls!
        if not side_fx and canonicalizable:
            warm_bytes, warm_rcpt = bridge.try_warm_reuse(
                plane="execute",
                operation="deterministic_route",
                canonical_input_bytes=canonical_in,
                idempotency_key=exec_idem_key,
                dependency_serials=_ledger_scope,
                denied=False,
                approval_required=False,
                has_external_side_effects=False,
                deterministic=True,
                ledger=getattr(compute_interceptor, "ledger", None),
                precomputed_input_sha256=meta.get("precomputed_input_sha256"),
                precomputed_identity_key=meta.get("precomputed_identity_key"),
                transfer_witness=transfer_witness,
            )
            if warm_bytes is not None and warm_rcpt is not None:
                response = json.loads(warm_bytes.decode("utf-8"))
                response["crystallis_universal"] = warm_rcpt.to_dict()
                response.setdefault(
                    "edgek_runtime",
                    {
                        "attempt_id": "",
                        "provider": "crystallis_warm_displacement",
                        "timeout_seconds": 0,
                    },
                )
                return response

        compute = compute_interceptor.begin(ir, provider_name)
        compute_route = compute_interceptor.execution_route(compute)

        if compute_route == "deterministic":
            def _build_full_deterministic_response() -> bytes:
                base_resp = compute_interceptor.deterministic_response(compute)
                rcpt_inner = compute_interceptor.complete(
                    compute,
                    response=base_resp,
                    status="deterministic_succeeded",
                    provider_execution_requested=False,
                    behavior_preserved=True,
                )
                base_resp["edgek_compute"] = self._compute_summary(compute, rcpt_inner)
                base_resp["edgek_runtime"] = {
                    "attempt_id": "",
                    "provider": "deterministic_transform",
                    "timeout_seconds": 0,
                }
                return json.dumps(base_resp, sort_keys=True).encode("utf-8")

            raw_out, cryst_rcpt = bridge.execute_with_reuse(
                plane="execute",
                operation="deterministic_route",
                canonical_input_bytes=canonical_in,
                compute_fn=_build_full_deterministic_response,
                idempotency_key=exec_idem_key,
                dependency_serials=_ledger_scope,
                denied=False,
                approval_required=False,
                has_external_side_effects=side_fx,
                deterministic=(not side_fx and canonicalizable),
                ledger=_ledger_obj,
                precomputed_input_sha256=meta.get("precomputed_input_sha256"),
                precomputed_identity_key=meta.get("precomputed_identity_key"),
                transfer_witness=transfer_witness,
            )
            response = json.loads(raw_out.decode("utf-8")) if raw_out else compute_interceptor.deterministic_response(compute)
            response["crystallis_universal"] = cryst_rcpt.to_dict()
            return response
        if compute_route == "reuse":
            response = compute_interceptor.reuse_response(compute)
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                status="reuse_succeeded",
                provider_execution_requested=False,
                behavior_preserved=True,
            )
            response["edgek_compute"] = self._compute_summary(compute, receipt)
            response["edgek_runtime"] = {
                "attempt_id": "",
                "provider": "verified_reuse",
                "timeout_seconds": 0,
            }
            return response
        if compute_route == "approval":
            receipt = compute_interceptor.complete(
                compute,
                status="approval_required",
                provider_execution_requested=False,
                error_type="approval_required",
            )
            return self._create_error_response(
                "APPROVAL_REQUIRED",
                compute.gate.reason,
                status_code=409,
                extra={"compute": self._compute_summary(compute, receipt)},
            )
        if compute_route == "escalate":
            receipt = compute_interceptor.complete(
                compute,
                status="compute_escalated",
                provider_execution_requested=False,
                error_type="compute_escalated",
            )
            return self._create_error_response(
                "COMPUTE_ESCALATED",
                compute.gate.reason,
                status_code=409,
                extra={"compute": self._compute_summary(compute, receipt)},
            )
        if compute_route == "local":
            response = compute_interceptor.local_inference_response(compute)
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                status="local_inference_selected",
                provider_execution_requested=False,
                behavior_preserved=None,
            )
            response["edgek_compute"] = self._compute_summary(compute, receipt)
            response["edgek_runtime"] = {
                "attempt_id": "",
                "provider": "local_inference",
                "timeout_seconds": 0,
            }
            return response
        durable_replay = self._durable_inference_replay(ir)
        if durable_replay is not None:
            response = {
                "object": "beast.durable_inference_replay",
                "replay": durable_replay.to_dict(),
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
            if durable_replay.replay_type == "cached_answer":
                response["text"] = durable_replay.payload.get("response", "")
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                status="durable_replay_succeeded",
                provider_execution_requested=False,
                behavior_preserved=True,
            )
            response["edgek_compute"] = self._compute_summary(compute, receipt)
            response["edgek_runtime"] = {
                "attempt_id": "",
                "provider": "durable_inference_storage",
                "timeout_seconds": 0,
            }
            return response
        crystal_boundary = self.crystal_runtime_boundary.decide_for_ir(ir, provider_name)
        crystal_request = crystal_boundary.get("request")
        crystal_decision = crystal_boundary.get("decision")
        if crystal_boundary.get("enabled") and not crystal_boundary.get("should_execute_provider") and crystal_decision is not None:
            response = self.crystal_runtime_boundary.response_from_decision(ir, crystal_decision)
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                status="crystal_runtime_reuse_succeeded",
                provider_execution_requested=False,
                behavior_preserved=True,
            )
            harness_receipt = self.crystal_runtime_boundary.harness_reuse_receipt(
                request=crystal_request,
                decision=crystal_decision,
                proof_local=crystal_boundary.get("proof_local") or {},
                staleness=crystal_boundary.get("staleness") or {},
                compute_receipt=receipt.to_dict() if hasattr(receipt, "to_dict") else asdict(receipt),
            )
            response["edgek_compute"] = self._compute_summary(compute, receipt)
            response.setdefault("edgek_crystal_runtime", {})
            response["edgek_crystal_runtime"]["proof_local"] = crystal_boundary.get("proof_local") or {}
            response["edgek_crystal_runtime"]["harness_receipt"] = harness_receipt
            response["edgek_runtime"] = {
                "attempt_id": "",
                "provider": "beast_crystal_runtime",
                "timeout_seconds": 0,
                "crystal_boundary": {
                    "reason": crystal_boundary.get("reason"),
                    "staleness": crystal_boundary.get("staleness") or {},
                    "proof_local": crystal_boundary.get("proof_local") or {},
                },
            }
            return response
        if self.integration_harness is not None and crystal_request is not None:
            harness_receipt = self.integration_harness.run(
                BeastHarnessRequest(
                    prompt=crystal_request.prompt,
                    model=crystal_request.model,
                    parameters=crystal_request.parameters,
                    provider=crystal_request.provider or provider_name,
                    task_class=crystal_request.task_class,
                    repo_fingerprint=crystal_request.repo_fingerprint,
                    policy_version=crystal_request.policy_version,
                    system_prompt=crystal_request.system_prompt,
                    tokenizer=crystal_request.tokenizer,
                    prompt_prefix=crystal_request.prompt_prefix,
                    preferred_engine=crystal_request.preferred_engine,
                    metadata={
                        **(crystal_request.metadata or {}),
                        "trace_id": crystal_request.metadata.get("trace_id") or compute.plan.plan_id,
                        "compute_plan_id": compute.plan.plan_id,
                        "compute_gate_id": compute.gate.gate_id,
                    },
                )
            )
            provider_result = harness_receipt.get("provider_result") if isinstance(harness_receipt.get("provider_result"), dict) else {}
            text = str(provider_result.get("response") or "")
            response = self._openai_text_response(
                ir,
                text,
                provider="beast_integration_harness",
                extra={"edgek_integration_harness_receipt": harness_receipt},
            )
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                status="integration_harness_succeeded" if harness_receipt.get("verification", {}).get("verified") else "integration_harness_unverified",
                provider_execution_requested=bool(provider_result.get("called")),
                behavior_preserved=bool(harness_receipt.get("verification", {}).get("verified")),
            )
            response["edgek_compute"] = self._compute_summary(compute, receipt)
            response["edgek_runtime"] = {
                "attempt_id": "",
                "provider": "beast_integration_harness",
                "timeout_seconds": 0,
                "crystal_boundary": {
                    "reason": crystal_boundary.get("reason"),
                    "staleness": crystal_boundary.get("staleness") or {},
                    "proof_local": crystal_boundary.get("proof_local") or {},
                },
            }
            return response
        specialist_response = await self._try_local_specialist(ir, route_decision, compute)
        if specialist_response is not None:
            return specialist_response
        # Governed interception (BEAST_GOVERNED_INTERCEPTION, default off): after every avoidance rung above
        # (deterministic, reuse, durable replay, crystal runtime, local specialist) has declined, a request that
        # carries an action schema goes through the one governed client: scorecard-ranked candidates,
        # schema-forced decoding, streamed early stop, breaker + fallback, and model_call receipts.
        governed_response = await self._try_governed_interception(ir, compute)
        if governed_response is not None:
            return governed_response
        admission = runtime_governor.begin_execution(
            provider=provider_name,
            model=ir.model,
            session_id=ir.metadata.get("session_id", "default"),
            metadata={
                "stream": ir.stream,
                "compute_plan_id": compute.plan.plan_id,
                "compute_gate_id": compute.gate.gate_id,
                "compute_mode": compute.plan.mode,
                "compute_recommended_rung": compute.gate.recommended_rung,
            }
        )
        if admission.allowed and getattr(admission, "pressure_factor", 1.0) < 1.0:
            # PSI pressure only shrinks the output budget through the governor's pressure policy.
            factor = float(admission.pressure_factor)
            if ir.max_tokens:
                ir.max_tokens = max(1, int(ir.max_tokens * factor))
            if isinstance(ir.metadata, dict):
                ir.metadata["pressure_budget"] = {"factor": factor, "reason": admission.pressure_reason,
                                                  "max_tokens": ir.max_tokens}
        if not admission.allowed:
            receipt = compute_interceptor.complete(
                compute,
                runtime_attempt_id=admission.attempt_id,
                status="runtime_rejected",
                provider_execution_requested=False,
                error_type="runtime_admission",
            )
            return self._create_error_response(
                "RUNTIME_DEFERRED",
                admission.reason,
                status_code=429 if admission.retry_after_seconds else 503,
                extra={
                    "attempt_id": admission.attempt_id,
                    "retry_after_seconds": admission.retry_after_seconds,
                    "compute": self._compute_summary(compute, receipt),
                }
            )

        try:
            if self._should_intercept_stream(ir):
                response = await asyncio.wait_for(
                    self._execute_intercepted_stream(provider_type, ir, compute),
                    timeout=admission.timeout_seconds,
                )
                success = "error" not in response
                runtime_governor.complete_execution(
                    attempt_id=admission.attempt_id,
                    provider=provider_name,
                    success=success,
                    error_type=response.get("error", {}).get("type", "") if not success else "",
                    error_message=response.get("error", {}).get("message", "") if not success else "",
                )
                stream_report = response.pop("_edgek_stream_interception_report", None)
                receipt = compute_interceptor.complete(
                    compute,
                    response=response,
                    runtime_attempt_id=admission.attempt_id,
                    status="stream_intercepted" if success else "stream_interception_error",
                    provider_execution_requested=True,
                    error_type=response.get("error", {}).get("type", "") if not success else "",
                    stream_report=stream_report,
                )
                if isinstance(response, dict):
                    response.setdefault("edgek_runtime", {
                        "attempt_id": admission.attempt_id,
                        "provider": provider_name,
                        "timeout_seconds": admission.timeout_seconds,
                    })
                    response.setdefault("edgek_compute", self._compute_summary(compute, receipt))
                    crystal_record = None
                    if success and crystal_request is not None:
                        crystal_record = self.crystal_runtime_boundary.record_provider_result(
                            crystal_request,
                            response,
                            route=provider_name,
                            engine=ir.model,
                            verified=True,
                            evidence={
                                "runtime_attempt_id": admission.attempt_id,
                                "compute_plan_id": compute.plan.plan_id,
                                "compute_gate_id": compute.gate.gate_id,
                                "stream_interception": stream_report.to_dict() if stream_report is not None else {},
                            },
                        )
                    if crystal_record is not None:
                        response.setdefault("edgek_crystal_record", crystal_record)
                return response
            response = await asyncio.wait_for(
                self._route_to_provider_with_live_relay(provider_type, ir),
                timeout=admission.timeout_seconds,
            )
            success = "error" not in response
            runtime_governor.complete_execution(
                attempt_id=admission.attempt_id,
                provider=provider_name,
                success=success,
                error_type=response.get("error", {}).get("type", "") if not success else "",
                error_message=response.get("error", {}).get("message", "") if not success else "",
            )
            receipt = compute_interceptor.complete(
                compute,
                response=response,
                runtime_attempt_id=admission.attempt_id,
                status="succeeded" if success else "provider_error",
                provider_execution_requested=True,
                error_type=response.get("error", {}).get("type", "") if not success else "",
            )
            crystal_record = None
            if success and crystal_request is not None:
                crystal_record = self.crystal_runtime_boundary.record_provider_result(
                    crystal_request,
                    response,
                    route=provider_name,
                    engine=ir.model,
                    verified=True,
                    evidence={
                        "runtime_attempt_id": admission.attempt_id,
                        "compute_plan_id": compute.plan.plan_id,
                        "compute_gate_id": compute.gate.gate_id,
                    },
                )
            if isinstance(response, dict):
                response.setdefault("edgek_runtime", {
                    "attempt_id": admission.attempt_id,
                    "provider": provider_name,
                    "timeout_seconds": admission.timeout_seconds,
                })
                response.setdefault("edgek_compute", self._compute_summary(compute, receipt))
                if crystal_record is not None:
                    response.setdefault("edgek_crystal_record", crystal_record)
            return response
        except asyncio.TimeoutError:
            runtime_governor.complete_execution(
                attempt_id=admission.attempt_id,
                provider=provider_name,
                success=False,
                error_type="timeout",
                error_message=f"Provider execution timed out after {admission.timeout_seconds}s",
            )
            receipt = compute_interceptor.complete(
                compute,
                runtime_attempt_id=admission.attempt_id,
                status="timeout",
                provider_execution_requested=True,
                error_type="timeout",
            )
            return self._create_error_response(
                "RUNTIME_TIMEOUT",
                f"Provider execution timed out after {admission.timeout_seconds}s",
                status_code=504,
                extra={"attempt_id": admission.attempt_id, "compute": self._compute_summary(compute, receipt)}
            )
        except Exception as e:
            runtime_governor.complete_execution(
                attempt_id=admission.attempt_id,
                provider=provider_name,
                success=False,
                error_type="runtime_exception",
                error_message=str(e),
            )
            receipt = compute_interceptor.complete(
                compute,
                runtime_attempt_id=admission.attempt_id,
                status="runtime_exception",
                provider_execution_requested=True,
                error_type="runtime_exception",
            )
            return self._create_error_response(
                "RUNTIME_ERROR",
                str(e),
                status_code=500,
                extra={"attempt_id": admission.attempt_id, "compute": self._compute_summary(compute, receipt)}
            )

    @staticmethod
    def _compute_summary(compute, receipt) -> Dict[str, Any]:
        return {
            "mode": compute.plan.mode,
            "enforced": compute.gate.enforced,
            "plan_id": compute.plan.plan_id,
            "gate_id": compute.gate.gate_id,
            "receipt_id": receipt.receipt_id,
            "selected_rung": compute.gate.selected_rung,
            "recommended_rung": compute.gate.recommended_rung,
            "predicted_avoidable_work": compute.gate.predicted_avoidable_work,
            "deterministic_shadow": {
                "attempts": receipt.deterministic_shadow_attempts,
                "verified": receipt.deterministic_shadow_verified,
                "calibrated": receipt.deterministic_shadow_calibrated,
                "agreements": receipt.deterministic_shadow_agreements,
            },
            "verified_reuse": {
                "decision": (compute.verified_reuse_decision or {}).get("decision"),
                "matched_capability": (compute.verified_reuse_decision or {}).get("matched_capability"),
                "confidence": (compute.verified_reuse_decision or {}).get("confidence"),
            },
            "adaptive_routing": {
                "decision": getattr(compute.adaptive_routing, "decision", None),
                "route": getattr(compute.adaptive_routing, "route", None),
                "requires_approval": getattr(compute.adaptive_routing, "requires_approval", None),
                "violations": getattr(getattr(compute.adaptive_routing, "budget_check", None), "violations", None),
            },
            "streaming": {
                "early_stopped": receipt.early_stopped,
                "stop_reason": receipt.stream_stop_reason,
                "tokens_saved": receipt.stream_tokens_saved,
                "repair_action": receipt.stream_repair_action,
                "upstream_cancel_requested": receipt.upstream_cancel_requested,
            },
        }

    def _should_intercept_stream(self, ir: EdgeKIR) -> bool:
        metadata = ir.metadata or {}
        # Never early-cancel structured source-edit output.  This is a
        # defence in depth guard for callers other than the proxy registry.
        # Action IR is validated only after its complete JSON object arrives;
        # a partial object is worse than no result because it can contain a
        # stale anchor or an incomplete replacement.
        if metadata.get("edgek_action_ir_required") is True:
            return False
        return bool(ir.stream and metadata.get("stream_interception_enabled") is True)

    def _durable_inference_replay(self, ir: EdgeKIR):
        metadata = ir.metadata or {}
        if metadata.get("durable_inference_replay_enabled") is not True:
            return None
        storage_path = metadata.get("durable_inference_storage_path")
        storage = DurableInferenceStorage(Path(storage_path)) if storage_path else DurableInferenceStorage()
        parameters = metadata.get("durable_parameters")
        if parameters is None:
            parameters = {
                "temperature": getattr(ir, "temperature", None),
                "max_tokens": getattr(ir, "max_tokens", None),
            }
        prompt_hash = metadata.get("prompt_hash") or metadata.get("durable_prompt_hash")
        if not prompt_hash:
            prompt_hash = "sha256:" + hashlib.sha256(
                json.dumps(getattr(ir, "messages", []) or [], sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        replay = storage.runtime_lookup_replay(
            task_class=metadata.get("task_class"),
            repo_fingerprint=metadata.get("repo_fingerprint"),
            prompt_hash=prompt_hash,
            model=getattr(ir, "model", None),
            parameters=parameters if isinstance(parameters, dict) else {},
            tokenizer=metadata.get("tokenizer"),
            prompt_prefix=metadata.get("prompt_prefix"),
            system_prompt=metadata.get("system_prompt"),
        )
        measured = metadata.get("measured_reuse_tokens_saved")
        if replay is not None and measured is not None:
            storage.replay_credit(replay.credit_id, measured_tokens_saved=self._optional_int(measured) or 0)
        return replay

    async def _execute_intercepted_stream(self, provider_type: ProviderType, ir: EdgeKIR, compute) -> Dict[str, Any]:
        metadata = ir.metadata or {}
        schema = metadata.get("stream_schema_contract") or metadata.get("governed_schema")
        max_tokens = self._optional_int(metadata.get("stream_max_output_tokens")) or ir.max_tokens
        baseline = self._optional_int(metadata.get("stream_baseline_output_tokens")) or ir.max_tokens
        interceptor = streaming_compute_interceptor
        if schema:
            interceptor = compute_plane.streaming_for(max_tokens=max_tokens or 4096, schema=schema)
        provider_stream = self._route_to_provider_stream(provider_type, ir)
        report = await interceptor.intercept_provider_stream(
            provider_stream,
            max_tokens=max_tokens,
            baseline_output_tokens=baseline,
            compute_gate=compute.gate,
        )
        content = "".join(report.emitted_chunks)
        response = self._openai_text_response(
            ir,
            content,
            provider="stream_interception",
            extra={
                "edgek_stream_interception": report.to_dict(),
                "_edgek_stream_interception_report": report,
            },
        )
        response["usage"]["completion_tokens"] = report.savings.emitted_tokens
        response["usage"]["total_tokens"] = response["usage"]["prompt_tokens"] + report.savings.emitted_tokens
        response["choices"][0]["finish_reason"] = report.final_state.stop_reason or "stop"
        return response

    async def _route_to_provider_stream(self, provider_type: ProviderType, ir: EdgeKIR):
        if provider_type == ProviderType.OPENAI:
            api_key = os.environ.get("OPENAI_API_KEY")
            if not api_key or api_key.startswith("sk-test") or "test" in api_key.lower():
                async for item in self._simulate_openai_stream(ir):
                    yield item
                return
            provider = OpenAIProvider(api_key=api_key)
            try:
                async for item in provider.complete_stream(ir):
                    yield item
            finally:
                await provider.close()
            return
        if provider_type == ProviderType.OPENAI_COMPATIBLE:
            config = self._openai_compatible_config(ir)
            provider_label = str(config.get("provider_id") or "openai_compatible")
            env_names = config.get("env") or []
            api_key_env = str(env_names[0] if env_names else f"{provider_label.upper()}_API_KEY")
            from app.kernel.compute.workstation_nim import coding_connection
            bridge = coding_connection(provider_label, ir.model)
            api_key = bridge.get("api_key") or os.environ.get(api_key_env, "")
            if not api_key:
                # Preserve the selected provider in the refusal/simulation
                # response; never silently claim that an OpenAI key is needed
                # for a NIM route.
                text = self._simulate_openai_compatible_response(ir, provider_label)["choices"][0]["message"]["content"]
                for chunk in self._stream_text_chunks(text):
                    yield {"choices": [{"delta": {"content": chunk}}]}
                yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
                return
            provider = OpenAIProvider(
                api_key=api_key,
                base_url=str(bridge.get("base_url") or config.get("base_url") or "").rstrip("/"),
            )
            try:
                async for item in provider.complete_stream(ir):
                    yield item
            finally:
                await provider.close()
            return
        if provider_type == ProviderType.ANTHROPIC:
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if not api_key:
                async for item in self._simulate_anthropic_stream(ir):
                    yield item
                return
            provider = AnthropicProvider(api_key=api_key)
            try:
                async for item in provider.complete_stream(ir):
                    yield item
            finally:
                await provider.close()
            return
        if provider_type == ProviderType.OLLAMA:
            native_base = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
            if native_base.endswith("/v1"):
                native_base = native_base[:-3]
            model = self._provider_model_name(ir.model, "ollama")
            prompt = self._messages_to_prompt(ir.messages)
            payload: Dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "stream": True,
                "keep_alive": "10m",
            }
            if ir.max_tokens:
                payload["options"] = {"num_predict": ir.max_tokens}
            # Pair Programmer source attachments are stable across several
            # turns.  Ask Ollama to prefill that system/source prefix once,
            # retain only its native continuation tokens in a sealed memfd,
            # then reuse them for subsequent requests.  This is deliberately
            # opt-in to this IDE surface: BEAST never claims generic KV blocks
            # can be restored into Ollama or another engine.
            context_plan = self._ollama_pair_context_plan(ir, model)
            if context_plan is not None:
                manager = self._ollama_context_manager_for(native_base)
                try:
                    block = await asyncio.to_thread(
                        manager.get_or_create_context,
                        model,
                        context_plan["prefix"],
                        context_plan["system"],
                        options={"num_ctx": context_plan["num_ctx"]},
                        keep_alive="10m",
                    )
                    prism = self._ollama_pair_prism_decision(ir, model, block.native_context_available)
                except Exception as exc:
                    # Context acceleration is optional: it must never turn a
                    # healthy local chat into a failed one.
                    self._observe_pair_acceleration(ir, "pair_programmer.context_unavailable", {
                        "model": model, "error_type": type(exc).__name__,
                    })
                else:
                    if block.native_context_available and prism["selected_route"] == ResidualRoute.NATIVE_CONTEXT.value:
                        payload["context"] = list(block.ollama_context)
                        payload["prompt"] = context_plan["continuation"]
                        payload.setdefault("options", {})["num_ctx"] = context_plan["num_ctx"]
                    ir.metadata["ollama_native_context"] = {
                        "context_id": block.context_id,
                        "reuse_mode": block.metadata.get("reuse_mode"),
                        "native_context_available": block.native_context_available,
                        "sealed_memfd": block.memfd is not None,
                        "prism": prism,
                    }
                    self._observe_pair_acceleration(ir, "pair_programmer.context_selected", {
                        "model": model,
                        "native_context_available": block.native_context_available,
                        "sealed_memfd": block.memfd is not None,
                        "reuse_mode": block.metadata.get("reuse_mode"),
                        "prism_route": prism["selected_route"],
                        "prism_decision_digest": prism["decision_digest"],
                    })
            async with self.http_client.stream(
                "POST",
                f"{native_base}/api/generate",
                headers={"Content-Type": "application/json"},
                json=payload,
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    text = str(data.get("response") or "")
                    if text:
                        yield {"choices": [{"delta": {"content": text}}]}
                    if data.get("done"):
                        yield {
                            "choices": [{
                                "delta": {},
                                "finish_reason": str(data.get("done_reason") or "stop"),
                            }]
                        }
                        return
            return
        async for item in self._simulate_openai_stream(ir):
            yield item

    def _ollama_context_manager_for(self, native_base: str) -> OllamaKVManager:
        if self._ollama_context_manager is None or self._ollama_context_base_url != native_base:
            if self._ollama_context_manager is not None:
                self._ollama_context_manager.close()
            self._ollama_context_manager = OllamaKVManager(ollama_url=native_base)
            self._ollama_context_base_url = native_base
        return self._ollama_context_manager

    def _ollama_pair_context_plan(self, ir: EdgeKIR, model: str) -> Optional[Dict[str, Any]]:
        metadata = ir.metadata or {}
        if str(metadata.get("edgek_surface") or "") != "beast_tui_live_session_stream":
            return None
        if os.environ.get("BEAST_OLLAMA_NATIVE_CONTEXT_REUSE", "1").strip().lower() in {"0", "false", "no", "off"}:
            return None
        system_parts = [str(item.get("content") or "") for item in ir.messages if item.get("role") == "system"]
        continuation_messages = [item for item in ir.messages if item.get("role") != "system"]
        if not system_parts or not continuation_messages:
            return None
        prefix = "\n\n".join(system_parts).strip()
        if not prefix:
            return None
        return {
            "system": "BEAST Pair Programmer governed source context.",
            "prefix": prefix,
            "continuation": self._messages_to_prompt(continuation_messages),
            "num_ctx": max(2048, min(8192, int(metadata.get("ollama_num_ctx") or 4096))),
            "model": model,
        }

    def _ollama_pair_prism_decision(self, ir: EdgeKIR, model: str, native_context_available: bool) -> Dict[str, str]:
        """Select the local continuation route without performing inference.

        This is the narrow PRISM use that belongs in an interactive stream: it
        arbitrates already-available local residues (native Ollama context vs a
        warm/fresh request).  It never replaces the response generator, and it
        does not manufacture a crystal or call another provider.
        """
        metadata = ir.metadata or {}
        workspace_id = str(metadata.get("workspace_id") or "workspace:local")
        privacy_domain = str(metadata.get("privacy_domain") or "local")
        request_digest = "sha256:" + hashlib.sha256(
            json.dumps({"model": model, "messages": ir.messages}, sort_keys=True, default=str).encode()
        ).hexdigest()
        request = ResidualComputeRequest(
            request_id="pair-programmer:" + request_digest[7:23],
            request_digest=request_digest,
            workspace_id=workspace_id,
            privacy_domain=privacy_domain,
            task_class="pair_programmer_chat",
        )
        candidates = [
            ResidualCandidate(
                candidate_id="pair-fresh-ollama",
                route=ResidualRoute.FRESH_OLLAMA,
                applicability=ApplicabilityState.APPLICABLE,
                verification=VerificationState.VERIFIED,
                authority=ResidualAuthority.INFERENCE_ONLY,
                predicted_latency_ms=250.0,
                predicted_cpu_ms=20.0,
                predicted_memory_bytes=0,
                predicted_monetary_cost=0.0,
                confidence=1.0,
                expected_quality=1.0,
                failure_probability=0.02,
                workspace_id=workspace_id,
                privacy_domain=privacy_domain,
                evidence_digest=request_digest,
            )
        ]
        if native_context_available:
            candidates.append(ResidualCandidate(
                candidate_id="pair-native-ollama-context",
                route=ResidualRoute.NATIVE_CONTEXT,
                applicability=ApplicabilityState.APPLICABLE,
                verification=VerificationState.VERIFIED,
                authority=ResidualAuthority.CONTEXT_ONLY,
                predicted_latency_ms=5.0,
                predicted_cpu_ms=1.0,
                predicted_memory_bytes=0,
                predicted_monetary_cost=0.0,
                confidence=1.0,
                expected_quality=1.0,
                failure_probability=0.01,
                workspace_id=workspace_id,
                privacy_domain=privacy_domain,
                evidence_digest=request_digest,
            ))
        decision = ResidualComputeGovernor({"local_ollama": lambda _request: candidates}).decide(request)
        return {
            "selected_route": decision.selected_route.value if decision.selected_route else ResidualRoute.FRESH_OLLAMA.value,
            "decision_digest": decision.decision_digest,
        }

    def _observe_pair_acceleration(self, ir: EdgeKIR, event_type: str, payload: Dict[str, Any]) -> None:
        if self.sensorium is None:
            return
        try:
            metadata = ir.metadata or {}
            self.sensorium.observe_owned(
                event_type=event_type,
                source="ollama_pair_programmer",
                payload_schema="beast.sensor.pair_programmer_context.v1",
                mission_id=str(metadata.get("session_id") or ""),
                workspace_id=str(metadata.get("workspace_id") or "workspace:local"),
                payload=payload,
            )
        except Exception:
            # Sensorium is observational and must never interrupt chat.
            return

    async def _route_to_provider_with_live_relay(self, provider_type: ProviderType, ir: EdgeKIR) -> Dict[str, Any]:
        """Relay provider deltas to an in-process observer while preserving PREC.

        Only callers that explicitly install the callback take this route. The
        normal executor lifecycle (compute admission, runtime governor,
        crystallization caller, receipts, and final response) remains intact;
        the callback merely gives a compatible SSE boundary immediate access to
        already-governed upstream deltas.
        """
        callback = (ir.metadata or {}).get("edgek_live_token_callback")
        if callback is None:
            return await self._route_to_provider(provider_type, ir)

        parts: list[str] = []
        finish_reason = "stop"
        async for event in self._route_to_provider_stream(provider_type, ir):
            text = self._stream_event_text(event)
            if text:
                parts.append(text)
                result = callback(text)
                if hasattr(result, "__await__"):
                    await result
            if isinstance(event, dict):
                choices = event.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    finish_reason = str(choices[0].get("finish_reason") or finish_reason)
        response = self._openai_text_response(
            ir,
            "".join(parts),
            provider=str((ir.metadata or {}).get("edgek_provider") or provider_type.value),
        )
        response["choices"][0]["finish_reason"] = finish_reason
        response["edgek_live_token_relay"] = True
        return response

    @staticmethod
    def _stream_event_text(event: Any) -> str:
        if isinstance(event, str):
            return event
        if not isinstance(event, dict):
            return ""
        choices = event.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            first = choices[0]
            delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}
            message = first.get("message") if isinstance(first.get("message"), dict) else {}
            return str(delta.get("content") or message.get("content") or first.get("text") or "")
        delta = event.get("delta") if isinstance(event.get("delta"), dict) else {}
        return str(event.get("text") or event.get("completion") or delta.get("text") or "")

    async def _simulate_openai_stream(self, ir: EdgeKIR):
        text = str((ir.metadata or {}).get("simulated_stream_text") or self._simulate_openai_response(ir)["choices"][0]["message"]["content"])
        for chunk in self._stream_text_chunks(text):
            yield {"choices": [{"delta": {"content": chunk}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    async def _simulate_anthropic_stream(self, ir: EdgeKIR):
        content = self._simulate_anthropic_response(ir)["content"][0]["text"]
        text = str((ir.metadata or {}).get("simulated_stream_text") or content)
        for chunk in self._stream_text_chunks(text):
            yield {"type": "content_block_delta", "delta": {"type": "text_delta", "text": chunk}}
        yield {"type": "message_delta", "stop_reason": "end_turn"}

    @staticmethod
    def _stream_text_chunks(text: str):
        size = 24
        for index in range(0, len(text), size):
            yield text[index:index + size]

    @staticmethod
    def _optional_int(value: Any) -> Optional[int]:
        if value in (None, ""):
            return None
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return None

    async def _route_to_provider(self, provider_type: ProviderType, ir: EdgeKIR) -> Dict[str, Any]:
        """Route to the appropriate provider implementation."""
        if provider_type == ProviderType.OPENAI:
            return await self._execute_openai(ir)
        if provider_type == ProviderType.ANTHROPIC:
            return await self._execute_anthropic(ir)
        if provider_type == ProviderType.GEMINI:
            return await self._execute_gemini(ir)
        if provider_type == ProviderType.HUGGINGFACE:
            return await self._execute_openai_compatible(
                ir,
                provider_label="huggingface",
                api_key_env="HF_TOKEN",
                base_url=os.environ.get("HF_INFERENCE_BASE_URL", "https://router.huggingface.co/v1"),
                missing_key_response=self._simulate_huggingface_response,
            )
        if provider_type == ProviderType.TGI:
            return await self._execute_tgi(ir)
        if provider_type == ProviderType.LITELLM:
            return await self._execute_openai_compatible(
                ir,
                provider_label="litellm",
                api_key_env="LITELLM_API_KEY",
                base_url=os.environ.get("LITELLM_BASE_URL", "http://127.0.0.1:4000/v1"),
                allow_missing_key=True,
                missing_key_response=self._simulate_litellm_response,
            )
        if provider_type == ProviderType.OPENAI_COMPATIBLE:
            config = self._openai_compatible_config(ir)
            provider_label = str(config.get("provider_id") or ir.metadata.get("edgek_provider") or "openai_compatible")
            env_names = config.get("env") or []
            api_key_env = env_names[0] if env_names else f"{provider_label.upper()}_API_KEY"
            return await self._execute_openai_compatible(
                ir,
                provider_label=provider_label,
                api_key_env=str(api_key_env),
                base_url=str(config.get("base_url") or "http://127.0.0.1:4000/v1"),
                missing_key_response=lambda request_ir: self._simulate_openai_compatible_response(request_ir, provider_label),
            )
        if provider_type == ProviderType.OLLAMA:
            return await self._execute_ollama(
                ir,
                provider_label="ollama",
                base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            )
        return await self._execute_openai(ir)

    async def _execute_ollama(
        self,
        ir: EdgeKIR,
        *,
        provider_label: str,
        base_url: str,
    ) -> Dict[str, Any]:
        """Execute against Ollama's native /api/generate endpoint with Forge KV context reuse."""
        # The governed Ollama lane uses the native API.  Older desktop
        # profiles exported the OpenAI-compatible ``/v1`` suffix; tolerate
        # that legacy setting rather than issuing the invalid
        # ``/v1/api/generate`` request.
        native_base = base_url.rstrip("/")
        if native_base.endswith("/v1"):
            native_base = native_base[:-3]
        url = f"{native_base}/api/generate"
        model = self._provider_model_name(ir.model, provider_label)
        
        prompt = self._messages_to_prompt(ir.messages)
        
        # Phase 5: Try to get/create Forge KV context for Ollama
        forge_kv_context = None
        forge_kv_result = None
        if self._forge_kv_coordinator is not None:
            try:
                # Build ForgeKVRequest from IR
                metadata = ir.metadata or {}
                forge_request = ForgeKVRequest(
                    task_class=str(metadata.get("task_class") or "chat"),
                    model=model,
                    prompt=prompt,
                    prompt_prefix=str(metadata.get("prompt_prefix") or ""),
                    system_prompt=str(metadata.get("system_prompt") or ""),
                    model_digest=str(metadata.get("model_digest") or ""),
                    tokenizer_hint=str(metadata.get("tokenizer_hint") or ""),
                    template=str(metadata.get("template") or ""),
                    options=dict(metadata.get("options") or {}),
                    workspace_id=str(metadata.get("workspace_id") or "default"),
                    privacy_domain=str(metadata.get("privacy_domain") or "local"),
                    mission_id=str(metadata.get("mission_id") or ""),
                    max_tokens=ir.max_tokens or 128,
                )
                forge_kv_result = self._forge_kv_coordinator.run(forge_request, timeout=5.0)
                forge_kv_context = forge_kv_result.get("context", [])
                logger.info("Forge KV context reuse: mode=%s, context_len=%d, prompt_eval_count=%d",
                           forge_kv_result.get("inference", {}).get("reuse_mode", "unknown"),
                           len(forge_kv_context) if forge_kv_context else 0,
                           forge_kv_result.get("economics", {}).get("prompt_eval_count", 0))
            except Exception as e:
                logger.warning("Forge KV coordinator failed, falling back to direct Ollama: %s", e)
                forge_kv_context = None
                forge_kv_result = None
        
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
        }
        if ir.max_tokens:
            payload["options"] = {"num_predict": ir.max_tokens}
        # Include Forge KV context if available
        if forge_kv_context:
            payload["context"] = forge_kv_context

        headers = {"Content-Type": "application/json"}
        try:
            response = await self.http_client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            
            # If we got a new context from Ollama, update the Forge KV coordinator's manager
            if forge_kv_result is not None and self._forge_kv_coordinator is not None:
                new_context = data.get("context")
                if isinstance(new_context, list) and all(isinstance(x, int) for x in new_context):
                    try:
                        # The coordinator's manager has the context block - update it
                        # This is a best-effort update; the manager will handle deduplication
                        manager = self._forge_kv_coordinator.manager
                        # Find the block that was used and update its context
                        for block in manager.contexts.values():
                            if block.model == model and block.prompt_prefix == (metadata.get("prompt_prefix") or ""):
                                block.ollama_context = new_context
                                block.last_used_at = datetime.now(timezone.utc).isoformat()
                                block.use_count += 1
                                break
                    except Exception as e:
                        logger.warning("Failed to update Forge KV context after generation: %s", e)
            
            # Map Ollama's response format to OpenAI format
            text = data.get("response", "")
            extra = {"raw_ollama": data}
            if forge_kv_result is not None:
                extra["forge_kv_reuse"] = forge_kv_result
            mapped_response = self._openai_text_response(ir, text, provider=provider_label, extra=extra)
            return mapped_response
        except httpx.HTTPStatusError as e:
            detail = self._provider_error_detail(e.response.text)
            logger.error("%s API error: %s - %s", provider_label, e.response.status_code, detail[:500])
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"{provider_label} API error: {e.response.status_code}: {detail}",
                status_code=e.response.status_code,
            )
        except Exception as e:
            logger.error("%s request failed: %s", provider_label, e)
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500,
            )

    @staticmethod
    def _openai_compatible_config(ir: EdgeKIR) -> Dict[str, Any]:
        """Resolve the selected registry lane into an executable endpoint.

        The gateway's provider registry is authoritative for NIM credentials
        and base URLs.  Without this bridge, a ``nvidia_nim`` metadata value
        was not an enum member and incorrectly fell through to OpenAI.
        """
        metadata = ir.metadata or {}
        config = dict(metadata.get("provider_config") or {})
        provider_id = str(
            config.get("provider_id")
            or metadata.get("route_provider")
            or metadata.get("provider")
            or metadata.get("edgek_provider")
            or ""
        ).strip()
        if provider_id:
            record = next(
                (item for item in ProviderRegistry().records(include_disabled=True) if item.provider_id == provider_id),
                None,
            )
            if record and record.openai_compatible:
                config = {**record.to_dict(), **config}
        return config
    
    def _determine_provider_type(self, ir: EdgeKIR) -> ProviderType:
        """Determine which provider to route to based on the IR"""
        # The proxy stamps the selected backend before governance runs.  Some
        # governance transformations intentionally minimize route metadata,
        # but this marker remains the unambiguous execution contract.  Honor
        # it before model-name inference so an Ollama IDE turn cannot degrade
        # into the legacy OpenAI simulation fallback.
        backend_from_metadata = str((ir.metadata or {}).get("edgek_provider_backend") or "").strip()
        if backend_from_metadata == "ollama":
            return ProviderType.OLLAMA
        # TGI speaks the OpenAI wire format, but it is not a generic
        # OpenAI-compatible/LiteLLM lane.  The registry stamps
        # ``route_provider=openai_compatible`` for protocol shape, while the
        # explicit provider identity remains ``tgi``.  Honor that identity so
        # the discovered served model name is sent directly to TGI instead of
        # being rejected as an unknown LiteLLM model alias.
        explicit_provider = str(
            (ir.metadata or {}).get("edgek_provider")
            or (ir.metadata or {}).get("provider")
            or ""
        ).strip().lower().replace("-", "_")
        if explicit_provider in {"tgi", "llamacpp", "llama_cpp"}:
            return ProviderType.TGI
        provider_from_metadata = ir.metadata.get("route_provider") or ir.metadata.get("provider")
        if provider_from_metadata:
            try:
                return ProviderType(provider_from_metadata)
            except ValueError:
                pass
        if provider_from_metadata:
            record = next(
                (item for item in ProviderRegistry().records(include_disabled=True) if item.provider_id == provider_from_metadata),
                None,
            )
            if record:
                backend_routes = {
                    "native_anthropic": ProviderType.ANTHROPIC,
                    "native_gemini": ProviderType.GEMINI,
                    "native_huggingface": ProviderType.HUGGINGFACE,
                    "litellm": ProviderType.LITELLM,
                    "ollama": ProviderType.OLLAMA,
                }
                if record.openai_compatible or record.backend == "openai_compatible":
                    return ProviderType.OPENAI_COMPATIBLE
                if record.backend in backend_routes:
                    return backend_routes[record.backend]
        
        # Infer from model name
        if ir.model.startswith("gpt"):
            return ProviderType.OPENAI
        elif ir.model.startswith("claude"):
            return ProviderType.ANTHROPIC
        elif ir.model.startswith("gemini"):
            return ProviderType.GEMINI
        elif ir.model.startswith("hf/") or ir.model.startswith("huggingface/"):
            return ProviderType.HUGGINGFACE
        elif ir.model.startswith("tgi/") or ir.model.startswith("llamacpp/"):
            return ProviderType.TGI
        elif ir.model.startswith("litellm/"):
            return ProviderType.LITELLM
        elif provider_from_metadata == "openai_compatible":
            return ProviderType.OPENAI_COMPATIBLE
        elif provider_from_metadata == "ollama":
            return ProviderType.OLLAMA
        
        # Default to OpenAI for compatibility
        return ProviderType.OPENAI
    
    async def _execute_openai(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Execute request against OpenAI API"""
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key or api_key.startswith("sk-test") or "test" in api_key.lower():
            logger.warning("OPENAI_API_KEY not set, returning simulated response")
            return self._simulate_openai_response(ir)
        
        try:
            provider = OpenAIProvider(api_key=api_key)
            response = await provider.complete(ir)
            await provider.close()
            return response
        except httpx.HTTPStatusError as e:
            logger.error(f"OpenAI API error: {e.response.status_code} - {e.response.text}")
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"OpenAI API error: {e.response.status_code}",
                status_code=e.response.status_code
            )
        except Exception as e:
            logger.error(f"OpenAI request failed: {e}")
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500
            )

    async def _execute_openai_compatible(
        self,
        ir: EdgeKIR,
        *,
        provider_label: str,
        api_key_env: str,
        base_url: str,
        allow_missing_key: bool = False,
        missing_key_response=None,
    ) -> Dict[str, Any]:
        """Execute against an OpenAI-compatible chat/completions endpoint."""
        from app.kernel.compute.workstation_nim import coding_connection
        bridge = coding_connection(provider_label, ir.model)
        api_key = bridge.get("api_key") or os.environ.get(api_key_env, "")
        base_url = bridge.get("base_url") or base_url
        if not api_key and not allow_missing_key:
            logger.warning("%s not set, returning simulated %s response", api_key_env, provider_label)
            return missing_key_response(ir) if missing_key_response else self._simulate_openai_response(ir)
        url = f"{base_url.rstrip('/')}/chat/completions"
        model = self._provider_model_name(ir.model, provider_label)
        payload = self._openai_chat_payload(ir, model)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if provider_label == "huggingface":
            headers["X-Wait-For-Model"] = "true"
        try:
            response = await self.http_client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                data.setdefault("edgek_provider", provider_label)
            return data
        except httpx.HTTPStatusError as e:
            detail = self._provider_error_detail(e.response.text)
            logger.error("%s API error: %s - %s", provider_label, e.response.status_code, detail[:500])
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"{provider_label} API error: {e.response.status_code}: {detail}",
                status_code=e.response.status_code,
                extra={"provider": provider_label, "upstream_error": detail[:1200], "model": model},
            )
        except Exception as e:
            logger.error("%s request failed: %s", provider_label, e)
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500,
                extra={"provider": provider_label},
            )

    async def _execute_tgi(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Execute against local/remote Text Generation Inference, including llama.cpp backend."""
        base_url = self._normalize_tgi_base_url(os.environ.get("TGI_BASE_URL", "http://127.0.0.1:3000"))
        model = self._provider_model_name(ir.model, "tgi")
        api_key = os.environ.get("HF_TOKEN", "")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        # Modern TGI exposes OpenAI-compatible routes; fall back to /generate for older deployments.
        chat_url = f"{base_url.rstrip('/')}/v1/chat/completions"
        payload = self._openai_chat_payload(ir, model)
        try:
            response = await self.http_client.post(chat_url, headers=headers, json=payload)
            if response.status_code == 404:
                return await self._execute_tgi_generate(ir, base_url, headers)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                data.setdefault("edgek_provider", "tgi")
                data.setdefault("edgek_tgi_backend", os.environ.get("TGI_BACKEND", "llamacpp"))
            return data
        except httpx.HTTPStatusError as e:
            detail = self._provider_error_detail(e.response.text)
            logger.error("TGI API error: %s - %s", e.response.status_code, detail[:500])
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"TGI API error: {e.response.status_code}: {detail}",
                status_code=e.response.status_code,
                extra={"provider": "tgi", "upstream_error": detail[:1200], "model": model},
            )
        except Exception as e:
            logger.error("TGI request failed: %s", e)
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500,
                extra={"provider": "tgi"},
            )

    async def _execute_tgi_generate(self, ir: EdgeKIR, base_url: str, headers: Dict[str, str]) -> Dict[str, Any]:
        prompt = self._messages_to_prompt(ir.messages)
        payload = {
            "inputs": prompt,
            "parameters": {
                "max_new_tokens": ir.max_tokens or 256,
                "temperature": ir.temperature if ir.temperature is not None else 0.7,
                "top_p": ir.top_p if ir.top_p is not None else 0.95,
                "stop": ir.stop if isinstance(ir.stop, list) else ([ir.stop] if ir.stop else []),
            },
        }
        response = await self.http_client.post(f"{base_url.rstrip('/')}/generate", headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        text = data.get("generated_text") or data.get("details", {}).get("generated_text") or str(data)
        return self._openai_text_response(ir, text, provider="tgi", extra={"raw_tgi": data})

    async def _execute_gemini(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Execute a live Google AI Studio Gemini generateContent request."""
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            logger.warning("GEMINI_API_KEY/GOOGLE_API_KEY not set, returning simulated response")
            return self._simulate_gemini_response(ir)
        base_url = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
        model = self._provider_model_name(ir.model, "gemini")
        # Google retired the older 2.5 Flash route for new API users. Keep
        # persisted Pair Programmer selections compatible without requiring
        # an operator to repair every saved model choice by hand.
        if model == "gemini-2.5-flash":
            model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
        url = f"{base_url}/v1beta/models/{model}:generateContent"
        payload = self._gemini_payload(ir)
        try:
            response = await self.http_client.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                data.setdefault("edgek_provider", "gemini")
            return data
        except httpx.HTTPStatusError as e:
            logger.error("Gemini API error: %s - %s", e.response.status_code, e.response.text[:500])
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"Gemini API error: {e.response.status_code}",
                status_code=e.response.status_code,
                extra={"provider": "gemini"},
            )
        except Exception as e:
            logger.error("Gemini request failed: %s", e)
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500,
                extra={"provider": "gemini"},
            )

    def _openai_chat_payload(self, ir: EdgeKIR, model: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": ir.messages,
        }
        if ir.max_tokens:
            payload["max_tokens"] = ir.max_tokens
        if ir.temperature is not None:
            payload["temperature"] = ir.temperature
        if ir.top_p is not None:
            payload["top_p"] = ir.top_p
        if ir.tools:
            payload["tools"] = ir.tools
        if ir.tool_choice:
            payload["tool_choice"] = ir.tool_choice
        if ir.stop:
            payload["stop"] = ir.stop
        return payload

    def _gemini_payload(self, ir: EdgeKIR) -> Dict[str, Any]:
        contents = []
        system_parts = []
        for msg in ir.messages:
            role = msg.get("role", "user")
            content = str(msg.get("content", ""))
            if role == "system":
                system_parts.append({"text": content})
                continue
            contents.append({
                "role": "model" if role == "assistant" else "user",
                "parts": [{"text": content}],
            })
        payload: Dict[str, Any] = {"contents": contents or [{"role": "user", "parts": [{"text": ""}]}]}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        generation: Dict[str, Any] = {}
        if ir.max_tokens:
            generation["maxOutputTokens"] = ir.max_tokens
        if ir.temperature is not None:
            generation["temperature"] = ir.temperature
        if ir.top_p is not None:
            generation["topP"] = ir.top_p
        if ir.stop:
            generation["stopSequences"] = ir.stop if isinstance(ir.stop, list) else [ir.stop]
        if generation:
            payload["generationConfig"] = generation
        return payload

    def _provider_model_name(self, model: str, provider: str) -> str:
        prefixes = {
            "huggingface": ("hf/", "huggingface/"),
            "tgi": ("tgi/", "llamacpp/"),
            "litellm": ("litellm/",),
            "gemini": ("gemini/",),
        }.get(provider, ())
        for prefix in prefixes:
            if model.startswith(prefix):
                return model[len(prefix):]
        return model

    def _messages_to_prompt(self, messages: list) -> str:
        return "\n".join(f"{msg.get('role', 'user')}: {msg.get('content', '')}" for msg in messages)

    def _normalize_tgi_base_url(self, base_url: str) -> str:
        base = str(base_url or "").rstrip("/")
        return base[:-3] if base.endswith("/v1") else base

    def _provider_error_detail(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return "upstream returned an empty error body"
        try:
            data = json.loads(text)
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                return str(error.get("message") or error.get("provider_specific_fields", {}).get("error") or error)[:1200]
            if isinstance(data, dict) and data.get("message"):
                return str(data.get("message"))[:1200]
        except Exception:
            pass
        return text[:1200]

    def _specialist_dispatch(self):
        dispatch = getattr(self, "_swarm_specialist", None)
        if dispatch is None:
            from app.kernel.agents.swarm_specialist import OllamaSwarmRunner, SwarmSpecialistDispatch
            from app.kernel.governance.governor_spine import ComputeGovernorSpine

            governor = getattr(compute_interceptor, "governor", None)
            spine = getattr(governor, "spine", None)
            if spine is None:
                spine = ComputeGovernorSpine()
                if governor is not None:
                    governor.spine = spine
            dispatch = SwarmSpecialistDispatch(runner=OllamaSwarmRunner(), governor=spine)
            self._swarm_specialist = dispatch
        return dispatch

    async def _try_governed_interception(self, ir: EdgeKIR, compute) -> Optional[Dict[str, Any]]:
        from app.kernel.compute import governed_client as _gc

        metadata = ir.metadata if isinstance(ir.metadata, dict) else {}
        schema = metadata.get("governed_schema")
        if not _gc.enabled() or not isinstance(schema, dict):
            return None
        family = str(metadata.get("task_family") or "general")
        client = getattr(self, "_governed_client", None)
        if client is None:
            from app.kernel.governance.governor_spine import ComputeGovernorSpine, GovernorReceiptLog

            receipts = GovernorReceiptLog(Path(__file__).resolve().parents[3] / ".beast" / "governed-interception" / "receipts.jsonl")
            client = _gc.GovernedModelClient(_gc.default_candidates(), governor=ComputeGovernorSpine(receipts=receipts, enforce=True))
            self._governed_client = client

        def schema_only_verifier(value: Any) -> Dict[str, Any]:
            # Proxy callers verify downstream (tests, IDE apply); here acceptance means schema-valid.
            return {"passed": True, "reason": "schema_valid_proxy_caller_verifies"}

        result = await client.complete(family=family, messages=list(ir.messages or []), schema=schema,
                                       verify=schema_only_verifier, run_id=str(compute.plan.plan_id))
        text = json.dumps(result.value) if result.accepted else ""
        response = self._openai_text_response(ir, text, provider="beast_governed_interception",
                                              extra={"edgek_governed_interception": result.public()})
        calls = [c for c in result.calls if c.status not in {"skipped_circuit_open", "refused_governor"}]
        prompt = sum(c.tokens_prompt for c in calls)
        completion = sum(c.tokens_completion for c in calls)
        response["usage"] = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
        if not result.accepted:
            response["choices"][0]["finish_reason"] = "error"
        receipt = compute_interceptor.complete(
            compute,
            response=response,
            status="governed_interception_succeeded" if result.accepted else "governed_interception_failed",
            provider_execution_requested=bool(calls),
            behavior_preserved=bool(result.accepted),
        )
        response["edgek_compute"] = self._compute_summary(compute, receipt)
        response["edgek_runtime"] = {"attempt_id": "", "provider": result.accepted_by or "beast_governed_interception",
                                     "timeout_seconds": 0}
        return response

    async def _try_local_specialist(self, ir: EdgeKIR, route_decision: Any, compute: Any) -> Optional[Dict[str, Any]]:
        """Rung 2 of the cost ladder: a D9 local_specialist_adapter proposal, once the governor admits it, runs on
        a local Ollama swarm runner. Its output must pass the Quality Cascade, Output Governor and verifier gates;
        otherwise it is discarded and the provider path continues (BEAST_SWARM_SPECIALIST, default off)."""
        from app.kernel.agents.swarm_specialist import specialist_enabled

        route = getattr(getattr(route_decision, "route", None), "value", "")
        if route != "local_specialist_adapter" or not specialist_enabled():
            return None
        outcome = await self._specialist_dispatch().dispatch(ir, route_decision.to_dict(), run_id=compute.plan.plan_id)
        if isinstance(ir.metadata, dict):
            ir.metadata["local_specialist"] = outcome.receipt
        if not outcome.dispatched or outcome.response is None:
            logger.info("Local specialist not used (%s); provider path continues", outcome.reason)
            return None
        response = self._openai_text_response(ir, outcome.response["text"], provider="beast_local_specialist",
                                              extra={"edgek_local_specialist": outcome.receipt})
        response["model"] = outcome.response["model"]
        receipt = compute_interceptor.complete(
            compute,
            response=response,
            status="local_specialist_succeeded",
            provider_execution_requested=False,
            behavior_preserved=None,
        )
        response["edgek_compute"] = self._compute_summary(compute, receipt)
        response["edgek_runtime"] = {"attempt_id": "", "provider": "local_specialist", "timeout_seconds": 0}
        return response

    def _openai_text_response(
        self,
        ir: EdgeKIR,
        text: str,
        *,
        provider: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        response = {
            "id": f"{provider}-cmpl-{hash(text) % 1000000}",
            "object": "chat.completion",
            "created": 1234567890,
            "model": ir.model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": len(str(ir.messages)) // 4,
                "completion_tokens": len(text) // 4,
                "total_tokens": (len(str(ir.messages)) + len(text)) // 4,
            },
            "edgek_provider": provider,
        }
        if extra:
            response.update(extra)
        return response
    
    async def _execute_anthropic(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Execute request against Anthropic API"""
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            logger.warning("ANTHROPIC_API_KEY not set, returning simulated response")
            return self._simulate_anthropic_response(ir)
        
        try:
            provider = AnthropicProvider(api_key=api_key)
            response = await provider.complete(ir)
            await provider.close()
            return response
        except httpx.HTTPStatusError as e:
            logger.error(f"Anthropic API error: {e.response.status_code} - {e.response.text}")
            return self._create_error_response(
                "PROVIDER_ERROR",
                f"Anthropic API error: {e.response.status_code}",
                status_code=e.response.status_code
            )
        except Exception as e:
            logger.error(f"Anthropic request failed: {e}")
            return self._create_error_response(
                "PROVIDER_ERROR",
                str(e),
                status_code=500
            )
    
    def _simulate_openai_response(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Return a simulated response when API key is not available"""
        return {
            "id": f"chatcmpl-simulated-{hash(str(ir.messages)) % 1000000}",
            "object": "chat.completion",
            "created": 1234567890,
            "model": ir.model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": f"[SIMULATED] EdgeK BEAST Gateway would execute request for model {ir.model}. "
                                 f"Set OPENAI_API_KEY environment variable for real API calls.",
                    },
                    "finish_reason": "stop"
                }
            ],
            "usage": {
                "prompt_tokens": len(str(ir.messages)) // 4,
                "completion_tokens": 20,
                "total_tokens": (len(str(ir.messages)) // 4) + 20
            }
        }
    
    def _simulate_anthropic_response(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Return a simulated response when API key is not available"""
        return {
            "id": f"msg_simulated_{hash(str(ir.messages)) % 1000000}",
            "type": "message",
            "role": "assistant",
            "model": ir.model,
            "content": [
                {
                    "type": "text",
                    "text": f"[SIMULATED] EdgeK BEAST Gateway would execute request for model {ir.model}. "
                          f"Set ANTHROPIC_API_KEY environment variable for real API calls."
                }
            ],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": len(str(ir.messages)) // 4,
                "output_tokens": 20
            }
        }

    def _simulate_gemini_response(self, ir: EdgeKIR) -> Dict[str, Any]:
        """Return a simulated Gemini response when no live Google adapter is configured."""
        prompt_tokens = len(str(ir.messages)) // 4
        return {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "text": (
                                    f"[SIMULATED] EdgeK BEAST Gateway would execute Gemini request "
                                    f"for model {ir.model}. Configure a Google/OpenAI-compatible "
                                    f"backend for live Gemini calls."
                                )
                            }
                        ],
                    },
                    "finishReason": "STOP",
                    "index": 0,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": 28,
                "totalTokenCount": prompt_tokens + 28,
            },
        }

    def _simulate_huggingface_response(self, ir: EdgeKIR) -> Dict[str, Any]:
        return self._openai_text_response(
            ir,
            f"[SIMULATED] EdgeK BEAST would execute Hugging Face request for model {ir.model}. "
            "Set HF_TOKEN for live Hugging Face router or TGI calls.",
            provider="huggingface",
        )

    def _simulate_litellm_response(self, ir: EdgeKIR) -> Dict[str, Any]:
        return self._openai_text_response(
            ir,
            f"[SIMULATED] EdgeK BEAST would execute LiteLLM request for model {ir.model}. "
            "Start LiteLLM at LITELLM_BASE_URL for live proxy calls.",
            provider="litellm",
        )

    def _simulate_openai_compatible_response(self, ir: EdgeKIR, provider: str) -> Dict[str, Any]:
        return self._openai_text_response(
            ir,
            f"[SIMULATED] EdgeK BEAST would execute {provider} OpenAI-compatible request for model {ir.model}. "
            "Set provider credentials/base URL for live calls.",
            provider=provider,
        )
    
    def _create_error_response(
        self,
        error_type: str,
        message: str,
        status_code: int = 400,
        extra: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Create an error response in OpenAI format for compatibility"""
        error = {
            "error": {
                "message": message,
                "type": error_type,
                "code": error_type.lower(),
                "param": None,
                "status": status_code
            }
        }
        if extra:
            error["error"].update(extra)
        return error
    
    async def close(self):
        """Close the HTTP client and providers"""
        await self.http_client.aclose()
        for provider in self._providers.values():
            if hasattr(provider, 'close'):
                await provider.close()


# Global executor instance
executor = Executor()
