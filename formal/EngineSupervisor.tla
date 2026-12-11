---- MODULE EngineSupervisor ----
EXTENDS Naturals, FiniteSets

(*
  Formal model of packages/cad/src/cad_server/engine/supervisor.py:
  Supervisor.lease, Supervisor._grant, Supervisor.release, Supervisor.stop,
  and the `spawning` set tracking children still loading the kernel.

  Fixed = FALSE omits `spawning` tracking during stop(), letting an in-flight
  spawn finish after stop() returns and leak an orphan child process.
*)

CONSTANTS Keys, Cap, Fixed

VARIABLES
    table,       \* [Keys -> {"none", "idle", "leased"}]
    starting,    \* SUBSET Keys: keys with an in-flight launch()
    livePids,    \* SUBSET Keys: child OS processes currently alive
    stopped      \* BOOLEAN: Supervisor.stop() has completed

vars == <<table, starting, livePids, stopped>>

Occupied ==
    Cardinality({k \in Keys : table[k] # "none"}) + Cardinality(starting)

Init ==
    /\ table = [k \in Keys |-> "none"]
    /\ starting = {}
    /\ livePids = {}
    /\ stopped = FALSE

StartLaunch(k) ==
    /\ ~stopped
    /\ table[k] = "none"
    /\ k \notin starting
    /\ Occupied < Cap
    /\ starting' = starting \cup {k}
    /\ livePids' = livePids \cup {k}
    /\ UNCHANGED <<table, stopped>>

FinishLaunch(k) ==
    /\ k \in starting
    /\ starting' = starting \ {k}
    /\ IF stopped THEN
           IF Fixed THEN
               /\ livePids' = livePids \ {k}
               /\ UNCHANGED <<table, stopped>>
           ELSE
               /\ UNCHANGED <<table, livePids, stopped>>
       ELSE
           /\ table' = [table EXCEPT ![k] = "leased"]
           /\ UNCHANGED <<livePids, stopped>>

LeaseExisting(k) ==
    /\ ~stopped
    /\ table[k] = "idle"
    /\ table' = [table EXCEPT ![k] = "leased"]
    /\ UNCHANGED <<starting, livePids, stopped>>

Release(k) ==
    /\ ~stopped
    /\ table[k] = "leased"
    /\ table' = [table EXCEPT ![k] = "idle"]
    /\ UNCHANGED <<starting, livePids, stopped>>

EvictIdle(k) ==
    /\ ~stopped
    /\ table[k] = "idle"
    /\ table' = [table EXCEPT ![k] = "none"]
    /\ livePids' = livePids \ {k}
    /\ UNCHANGED <<starting, stopped>>

StopSupervisor ==
    /\ ~stopped
    /\ stopped' = TRUE
    /\ table' = [k \in Keys |-> "none"]
    /\ IF Fixed THEN
           livePids' = {}
       ELSE
           livePids' = livePids \ {k \in Keys : table[k] # "none"}
    /\ UNCHANGED starting

Done ==
    /\ stopped
    /\ starting = {}
    /\ UNCHANGED vars

Next ==
    \/ \E k \in Keys : StartLaunch(k)
    \/ \E k \in Keys : FinishLaunch(k)
    \/ \E k \in Keys : LeaseExisting(k)
    \/ \E k \in Keys : Release(k)
    \/ \E k \in Keys : EvictIdle(k)
    \/ StopSupervisor
    \/ Done

Spec == Init /\ [][Next]_vars

CapBound == Occupied <= Cap
NoOrphanAfterStop == (stopped /\ starting = {}) => (livePids = {})
TableMatchesLive == \A k \in Keys : (table[k] # "none") => (k \in livePids)
====
