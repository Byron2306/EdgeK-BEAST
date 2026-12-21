From Coq Require Import List Bool PeanoNat NArith Lia Arith.Wf_nat.
Require Import Reach Propagate Binding Continuity.
Import ListNotations.
Open Scope nat_scope.

(* Same indexed node definition and recursively identical ordered dependencies.
   Neither outputs nor digest comparisons occur in this definition. *)
Inductive structural (a b:net) : nat -> Prop :=
| keep : forall i, a i=b i ->
    (forall j, uses (b i) j -> structural a b j) -> structural a b i.

Lemma ports_intro d p : (forall j, uses d j -> p j=true) -> ports d p=true.
Proof.
 destruct d as [e v|e l r]; cbn; [reflexivity|].
 intro H. apply andb_true_iff. split.
 - destruct l; [apply H;left|];reflexivity.
 - destruct r; [apply H;right|];reflexivity.
Qed.
Definition local (a b:net) (p:nat->bool) i :=
 if same (a i) (b i) then ports (b i) p else false.
Definition matches n a b p := every n (fun i=>Bool.eqb (p i) (local a b p i)).
Theorem exact_structure n a b p : dag b n -> matches n a b p=true ->
 forall i, i<n -> (p i=true <-> structural a b i).
Proof.
 intros D C. induction i using lt_wf_ind. intro I.
 pose proof (at_index _ _ C i I) as E. apply Bool.eqb_prop in E.
 rewrite E. unfold local. destruct (same (a i) (b i)) as [S|N].
 - split.
   + intro P. constructor; [assumption|]. intros j U.
     pose proof (D i j I U). apply H;try lia. exact (port_ok _ _ P j U).
   + intro T. inversion T as [k EQ F];subst. apply ports_intro.
     intros j U. pose proof (D i j I U). apply H;try lia. apply F;assumption.
 - split; [discriminate|]. intro T. inversion T. contradiction.
Qed.
Theorem structural_value n a b s t :
 dag b n -> rows a n s=true -> rows b n t=true ->
 forall i, i<n -> structural a b i -> s i=t i.
Proof.
 intros D A B. induction i using lt_wf_ind. intros I T.
 inversion T as [k E F];subst.
 rewrite (eqv_ok _ _ (at_index _ _ A i I)),(eqv_ok _ _ (at_index _ _ B i I)),E.
 transitivity (compute splitOp (b i) s).
 - symmetry. apply local_eq;auto.
 - apply local_eq. intros j U. pose proof (D i j I U).
   apply H;try lia. apply F;assumption.
Qed.

(* Each observation bit means the two recorded opaque identity labels agree. *)
Definition sample := ((frame * change) * list bool)%type.
Definition flag (z:sample) i := nth i (snd z) false.
Definition old (z:sample) := fst (fst z).
Definition move (z:sample) := snd (fst z).
Definition fresh (z:sample) := dest (move z).
Definition stable z := structural (topology (old z)) (topology (fresh z)).
Definition equal_output z i := values (old z) i=values (fresh z) i.
Definition cases n z := filter (fun i=> negb (flag z i) &&
 eqv (values (old z) i) (values (fresh z) i)) (seq 0 n).
Definition test n z :=
 (length (snd z) =? n) && good n (old z) && good n (fresh z) &&
 matches n (topology (old z)) (topology (fresh z)) (flag z) &&
 every n (fun i=>mem i (region (move z)) || flag z i).
Definition result n z := forall i, i<n ->
 (flag z i=true <-> stable z i) /\
 (stable z i -> equal_output z i) /\
 (mem i (region (move z))=false -> stable z i /\ equal_output z i) /\
 (In i (cases n z) <-> ~stable z i /\ equal_output z i).
Lemma eqv_iff x y : eqv x y=true <-> x=y.
Proof. split; [apply eqv_ok|]. intro E. subst. destruct y;cbn;auto using N.eqb_refl. Qed.
Theorem test_sound n z : test n z=true -> result n z.
Proof.
 unfold test,good. repeat rewrite andb_true_iff.
 intros [[[[_ [_ A]] [D B]] C] S] i I.
 pose proof (order_ok _ _ D) as DAG.
 pose proof (exact_structure _ _ _ _ DAG C i I) as E.
 pose proof (structural_value _ _ _ _ _ DAG A B i I) as V.
 unfold equal_output,stable. split; [exact E|]. split; [exact V|]. split.
 - intro M. pose proof (at_index _ _ S i I) as F.
   change (mem i (region (move z)) || flag z i = true) in F. rewrite M in F. cbn [orb] in F. apply E in F. auto.
 - unfold cases. rewrite filter_In,in_seq,andb_true_iff,negb_true_iff,eqv_iff.
   assert (Q:0<=i<0+n) by lia.
   destruct (flag z i); simpl in E |- *;intuition congruence.
Qed.
Fixpoint pairs (f:frame) (xs:list change) :=
 match xs with []=>[] | x::tl => (f,x)::pairs (dest x) tl end.
Definition count_cases n zs := length (flat_map (cases n) zs).
Lemma all_checked n zs : forallb (test n) zs=true -> Forall (result n) zs.
Proof. rewrite forallb_forall,Forall_forall. intros H z Z. apply test_sound,H,Z. Qed.

Definition restored n a b :=
 negb (N.eqb (key a) (key b)) && good n a && good n b &&
 matches n (topology a) (topology b) (fun _=>true).
Theorem restoration n a b : restored n a b=true ->
 key a<>key b /\ forall i,i<n ->
 structural (topology a) (topology b) i /\ values a i=values b i.
Proof.
 unfold restored,good. repeat rewrite andb_true_iff.
 intros [[[K [_ A]] [D B]] M]. split.
 - apply N.eqb_neq. now apply negb_true_iff.
 - intros i I. pose proof (order_ok _ _ D) as G.
   pose proof (proj1 (exact_structure _ _ _ _ G M i I) eq_refl) as T.
   split;[assumption|]. exact (structural_value _ _ _ _ _ G A B i I T).
Qed.
Print Assumptions structural_value.
Print Assumptions test_sound.
Print Assumptions restoration.
