From Coq Require Import List Bool NArith PeanoNat Lia.
Require Import Geometry Propagate Binding Continuity Identity Fundamentum.
Import ListNotations.
Open Scope nat_scope.

(* A sufficient, value-only transport test. The target output is never read here. *)
Definition meet (d:node) (s:state) :=
 match d with
 | Gate true a b =>
   match get s a,get s b with
   | Some x,Some y => Some (N.land (byte x) (byte y))
   | _,_ => None end
 | _ => None end.
Definition compatible (d:node) (s t:state) :=
 match meet d s,meet d t with Some x,Some y=>N.eqb x y | _,_=>false end.
Lemma gate_fact d s v : meet d s=Some v ->
 compute packedOp d s=Some (N.lxor (N.ones 8) v).
Proof.
 destruct d as [e x|[|] l r];cbn [meet];try discriminate.
 cbn [compute]. destruct (get s l),(get s r);try discriminate.
 intro E. inversion E. reflexivity.
Qed.
Lemma equal_gate d s t : compatible d s t=true ->
 compute packedOp d s=compute packedOp d t /\ compute packedOp d s<>None.
Proof.
 unfold compatible. destruct (meet d s) eqn:X,(meet d t) eqn:Y;try discriminate.
 intro E. apply N.eqb_eq in E. subst. rewrite (gate_fact _ _ _ X),(gate_fact _ _ _ Y).
 split;congruence.
Qed.

(* R21 finite historical projection. A has branch number 2. *)
Inductive stage := Seed | Withdraw | Restore | Reissue | Stale | Missing.
Definition scoped z := Nat.eqb (branch (move z)) 2.
Definition current z q := if scoped z then
 match q with Seed=>1 | Withdraw=>2 | _=>3 end else 1.
Definition issued z q := if scoped z then
 match q with Reissue=>3 | _=>1 end else 1.
Definition active z q := match q with
 | Missing=>false | Withdraw=>negb (scoped z) | _=>true end.
Definition permit z q := active z q && (issued z q =? current z q).
Definition transport z i :=
 negb (flag z i) && negb (N.eqb (key (old z)) (key (fresh z))) &&
 (if same (topology (old z) i) (topology (fresh z) i) then
 compatible (topology (fresh z) i) (values (old z)) (values (fresh z))
 else false).
Definition selected n z := filter (transport z) (seq 0 n).
Definition allowed n q z := if permit z q then selected n z else [].
Definition population n q zs := length (flat_map (allowed n q) zs).

Section Bridge.
Variable n:nat.
Record request := Req { obs:sample; slot:nat; phase:stage }.
Definition retained r := values (old (obs r)) (slot r).
Definition target r := dense (topology (fresh (obs r))) n (slot r).
Definition origin_equation r :=
 let z:=obs r in let i:=slot r in
 retained r=compute packedOp (topology (old z) i) (values (old z)).
Definition source_ok r :=
 slot r<n /\ origin_equation r /\ ~stable (obs r) (slot r) /\
 key (old (obs r))<>key (fresh (obs r)).
Definition deps_ok r :=
 let z:=obs r in let i:=slot r in
 topology (old z) i=topology (fresh z) i /\
 compatible (topology (fresh z) i) (values (old z)) (values (fresh z))=true /\
 (forall j, uses (topology (fresh z) i) j ->
    values (fresh z) j=dense (topology (fresh z)) i j).
Definition version_ok r := issued (obs r) (phase r)=current (obs r) (phase r).
Definition policy_ok r := active (obs r) (phase r)=true.
Definition eligible_here := eligible request source_ok deps_ok version_ok policy_ok.
Definition local_link r :=
 let z:=obs r in let i:=slot r in
 compute packedOp (topology (old z) i) (values (old z))=target r /\
 compute packedOp (topology (old z) i) (values (old z))<>None.
Definition correct r := retained r=target r /\ retained r<>None.
Definition safe_byte r := correct r /\ version_ok r /\ policy_ok r /\
 ~stable (obs r) (slot r) /\ key (old (obs r))<>key (fresh (obs r)).
Definition valuation r (x:F) := match x with
 | A=>origin_equation r | B=>local_link r | C=>correct r | _=>False end.
Definition context := [A;B;Imp (And A B) C].
Definition derivation := Apply (Assume 2) (Pair (Assume 0) (Assume 1)).
Lemma facts r : eligible_here r -> Forall (sat (valuation r)) context.
Proof.
 destruct r as [z i q]. intros [[I [O _]] [[E [M Parents]] _]].
 unfold context. constructor.
 - exact O.
 - constructor.
   + change (local_link (Req z i q)). unfold local_link,target. cbn [obs slot].
     cbn [obs slot] in E,M,Parents,I.
     rewrite E. destruct (equal_gate _ _ _ M) as [G P].
     split;[|exact P]. rewrite G,dense_row by assumption.
     transitivity (compute splitOp (topology (fresh z) i) (values (fresh z))).
     * symmetry. apply local_eq;auto.
     * apply local_eq. exact Parents.
   + constructor;[|constructor].
     change (origin_equation (Req z i q) /\ local_link (Req z i q) -> correct (Req z i q)).
     unfold origin_equation,local_link,correct. intros [X [Y Z]]. split;congruence.
Qed.
Lemma refine r : eligible_here r -> sat (valuation r) C -> safe_byte r.
Proof.
 intros [[I [T [F0 K]]] [_ [V P]]] H.
 split;[exact H|]. split;[exact V|]. split;[exact P|]. split;[|exact K].
 exact F0.
Qed.
Theorem admission r : eligible_here r -> safe_byte r.
Proof.
 exact (reuse_conditional request source_ok deps_ok version_ok policy_ok safe_byte
  valuation context C facts refine derivation r eq_refl).
Qed.
Theorem admitted z : test n z=true -> forall q i,
 In i (allowed n q z) -> safe_byte (Req z i q).
Proof.
 intros T q i. unfold allowed. destruct (permit z q) eqn:P;[|contradiction].
 unfold permit in P. apply andb_true_iff in P as [A0 V]. apply Nat.eqb_eq in V.
 unfold selected. rewrite filter_In,in_seq. intros [I H].
 unfold transport in H. repeat rewrite andb_true_iff in H.
 destruct H as [[F0 K] M]. apply negb_true_iff in F0,K. apply N.eqb_neq in K.
 destruct (same _ _) as [E|E];[|discriminate].
 assert (L:i<n) by lia.
 pose proof (proj1 (test_sound _ _ T i L)) as R.
 unfold test,good in T. repeat rewrite andb_true_iff in T.
 destruct T as [[[[_ [_ O]] [D Y]] _] _].
 apply admission. unfold eligible_here,eligible,source_ok,origin_equation,retained,deps_ok,version_ok,policy_ok.
 cbn [slot obs phase]. split.
 - split;[exact L|]. split;[exact (eqv_ok _ _ (at_index _ _ O i L))|].
   split;[intro J;apply R in J;congruence|exact K].
 - split;[|split;assumption]. split;[exact E|]. split;[exact M|].
   intros j U. pose proof (order_ok _ _ D) as G.
   pose proof (G i j L U) as J.
   rewrite (rows_ok _ _ _ G Y j ltac:(lia)). rewrite !dense_row by lia. reflexivity.
Qed.
End Bridge.
Theorem withdrawal z : scoped z=true ->
 permit z Withdraw=false /\ permit z Restore=false /\
 permit z Stale=false /\ permit z Reissue=true.
Proof. intro H. unfold permit,active,issued,current. rewrite H. repeat split;reflexivity. Qed.
Theorem missing z : permit z Missing=false.
Proof. reflexivity. Qed.
Print Assumptions admission.
Print Assumptions admitted.
Print Assumptions withdrawal.
