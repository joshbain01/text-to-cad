---- MODULE McpSessions ----
EXTENDS Naturals

(*
  Formal model of packages/cad/src/cad_mcp/shim.py (Proxy._reopen, Proxy._post)
  paired with packages/cad/src/cad_server/mcp/http.py (Sessions.handle, _expire).

  Fixed = FALSE models releasing Proxy.lock before _open() without an in-flight
  single-flight Event, so two concurrent workers hitting 404 on stale session 1
  both open replacement sessions and leak the earlier one.
*)

CONSTANTS Workers, Fixed

VARIABLES
    serverSession,   \* Nat: current live session epoch on server (0 = expired/deleted)
    proxySession,    \* Nat: session epoch cached by Proxy
    reopening,       \* BOOLEAN: Proxy._reopening Event active
    wState,          \* [Workers -> {"idle", "saw404", "opening", "waiting", "done"}]
    opensForEpoch    \* Nat: number of initialize calls opened to replace epoch 1

vars == <<serverSession, proxySession, reopening, wState, opensForEpoch>>

Init ==
    /\ serverSession = 0
    /\ proxySession = 1
    /\ reopening = FALSE
    /\ wState = [w \in Workers |-> "idle"]
    /\ opensForEpoch = 0

HitStale404(w) ==
    /\ wState[w] = "idle"
    /\ serverSession = 0
    /\ proxySession = 1
    /\ wState' = [wState EXCEPT ![w] = "saw404"]
    /\ UNCHANGED <<serverSession, proxySession, reopening, opensForEpoch>>

UseFreshSession(w) ==
    /\ wState[w] = "idle"
    /\ proxySession > 1
    /\ proxySession = serverSession
    /\ wState' = [wState EXCEPT ![w] = "done"]
    /\ UNCHANGED <<serverSession, proxySession, reopening, opensForEpoch>>

BeginReopen(w) ==
    /\ wState[w] = "saw404"
    /\ IF proxySession # 1 THEN
           /\ wState' = [wState EXCEPT ![w] = "done"]
           /\ UNCHANGED <<serverSession, proxySession, reopening, opensForEpoch>>
       ELSE IF Fixed /\ reopening THEN
           /\ wState' = [wState EXCEPT ![w] = "waiting"]
           /\ UNCHANGED <<serverSession, proxySession, reopening, opensForEpoch>>
       ELSE
           /\ wState' = [wState EXCEPT ![w] = "opening"]
           /\ reopening' = IF Fixed THEN TRUE ELSE reopening
           /\ UNCHANGED <<serverSession, proxySession, opensForEpoch>>

FinishReopen(w) ==
    /\ wState[w] = "opening"
    /\ opensForEpoch' = opensForEpoch + 1
    /\ serverSession' = 1 + opensForEpoch + 1
    /\ proxySession' = 1 + opensForEpoch + 1
    /\ reopening' = FALSE
    /\ wState' = [wState EXCEPT ![w] = "done"]

WakeWaiter(w) ==
    /\ wState[w] = "waiting"
    /\ ~reopening
    /\ wState' = [wState EXCEPT ![w] = "saw404"]
    /\ UNCHANGED <<serverSession, proxySession, reopening, opensForEpoch>>

Done ==
    /\ \A w \in Workers : wState[w] = "done"
    /\ UNCHANGED vars

Next ==
    \/ \E w \in Workers : HitStale404(w)
    \/ \E w \in Workers : UseFreshSession(w)
    \/ \E w \in Workers : BeginReopen(w)
    \/ \E w \in Workers : FinishReopen(w)
    \/ \E w \in Workers : WakeWaiter(w)
    \/ Done

Spec == Init /\ [][Next]_vars

SingleFlightReopen == opensForEpoch <= 1
ConsistentProxy == (\A w \in Workers : wState[w] = "done") => (proxySession = serverSession /\ serverSession > 1)
====
