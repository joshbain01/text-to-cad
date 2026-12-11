---- MODULE DesignGate ----
EXTENDS Naturals

(*
  Formal model of tools/engineering-kit/{stamps,gate}.py:
  DAG pipeline spec -> cad -> verify -> release with content-hashed staleness stamps.

  Fixed = FALSE allows release to check only `verify`'s own hash without verifying
  transitive upstream hashes (`spec` -> `cad` -> `verify`), permitting a stale
  release after an upstream edit.
*)

CONSTANTS Fixed

VARIABLES
    specVer,       \* 1..2: current version of spec input
    cadBuiltOn,    \* 0..2: specVer that `cad` built from
    verifyBuiltOn, \* 0..2: cadBuiltOn that `verify` checked
    verifyPassed,  \* BOOLEAN
    released       \* BOOLEAN

vars == <<specVer, cadBuiltOn, verifyBuiltOn, verifyPassed, released>>

Init ==
    /\ specVer = 1
    /\ cadBuiltOn = 0
    /\ verifyBuiltOn = 0
    /\ verifyPassed = FALSE
    /\ released = FALSE

EditSpec ==
    /\ specVer = 1
    /\ ~released
    /\ specVer' = 2
    /\ UNCHANGED <<cadBuiltOn, verifyBuiltOn, verifyPassed, released>>

RunCad ==
    /\ ~released
    /\ cadBuiltOn' = specVer
    /\ UNCHANGED <<specVer, verifyBuiltOn, verifyPassed, released>>

RunVerify ==
    /\ ~released
    /\ cadBuiltOn > 0
    /\ verifyBuiltOn' = cadBuiltOn
    /\ verifyPassed' = TRUE
    /\ UNCHANGED <<specVer, cadBuiltOn, released>>

ApproveRelease ==
    /\ ~released
    /\ verifyPassed
    /\ IF Fixed THEN
           /\ cadBuiltOn = specVer
           /\ verifyBuiltOn = cadBuiltOn
       ELSE
           verifyBuiltOn > 0
    /\ released' = TRUE
    /\ UNCHANGED <<specVer, cadBuiltOn, verifyBuiltOn, verifyPassed>>

Done ==
    /\ released
    /\ UNCHANGED vars

Next ==
    \/ EditSpec
    \/ RunCad
    \/ RunVerify
    \/ ApproveRelease
    \/ Done

Spec == Init /\ [][Next]_vars

NoStaleRelease == released => (verifyPassed /\ cadBuiltOn = specVer /\ verifyBuiltOn = specVer)
====
