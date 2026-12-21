From Coq Require Import List Bool NArith PeanoNat Arith.Wf_nat Lia.
Require Import Reach Propagate.
Import ListNotations.
Open Scope nat_scope.

Definition every n f := forallb f (seq 0 n).
Lemma at_index n f : every n f = true -> forall i, i<n -> f i=true.
Proof. unfold every. rewrite forallb_forall. intros H i L. apply H,in_seq. lia. Qed.

Definition ports (d:node) (p:nat->bool) :=
 let ok := fun x => match x with None=>true | Some j=>p j end in
 match d with Input _ _ => true | Gate _ a b => ok a && ok b end.
Lemma port_ok d p : ports d p=true -> forall j, uses d j -> p j=true.
Proof.
 destruct d as [e v|e a b]; cbn; [tauto|].
 rewrite andb_true_iff. intros [A B] j [E|E]; subst; assumption.
Qed.
Definition ordered (g:net) n := every n (fun i=>ports (g i) (fun j=>j <? i)).
Lemma order_ok g n : ordered g n=true -> dag g n.
Proof.
 intros H i j I U. apply Nat.ltb_lt.
 apply (port_ok _ _ (at_index _ _ H i I) j U).
Qed.
Definition same (x y:node) : {x=y}+{x<>y}.
Proof. decide equality; try apply Bool.bool_dec; try apply N.eq_dec; decide equality;apply Nat.eq_dec. Defined.
Definition covered (o g:net) n e :=
 every n (fun i=> (if same (o i) (g i) then true else has (n,i) e) &&
                    ports (g i) (fun j=>has (j,i) e)).
Lemma in_edges x e : has x e=true -> In x e.
Proof. unfold has. destruct (in_dec edge_dec x e); congruence. Qed.
Lemma cover_ok o g n e : covered o g n e=true -> covers o g n e.
Proof.
 intro H. pose proof (at_index _ _ H) as A. split.
 - intros i I D. specialize (A i I). apply andb_true_iff in A as [X _].
   destruct (same (o i) (g i)); [contradiction|now apply in_edges].
 - intros i j I U. specialize (A i I). apply andb_true_iff in A as [_ X].
   apply in_edges. exact (port_ok _ _ X j U).
Qed.

(* Check each supplied row once, avoiding exponential unfolding of dense. *)
Definition eqv (a b:option N) :=
 match a,b with None,None=>true | Some x,Some y=>N.eqb x y | _,_=>false end.
Lemma eqv_ok a b : eqv a b=true -> a=b.
Proof. destruct a,b; cbn; try congruence. intro H. now apply N.eqb_eq in H; subst. Qed.
Definition rows (g:net) n (s:state) :=
 every n (fun i=>eqv (s i) (compute packedOp (g i) s)).
Lemma rows_ok g n s : dag g n -> rows g n s=true ->
 forall i, i<n -> s i=dense g n i.
Proof.
 intros D R. assert (A:forall i, i<n -> forall m, i<m -> s i=dense g m i).
 { induction i using lt_wf_ind. intros I m M. rewrite dense_row by assumption.
   rewrite (eqv_ok _ _ (at_index _ _ R i I)).
   transitivity (compute splitOp (g i) s).
   - symmetry. apply local_eq. auto.
   - apply local_eq. intros j U. pose proof (D i j I U). apply H; lia. }
 intros. apply A; assumption.
Qed.
Lemma pass_cache g d (a b:state) n : dag g n ->
 (forall i, i<n -> a i=b i) ->
 forall i, i<n -> pass splitOp g d a n i=pass splitOp g d b n i.
Proof.
 intros D E. induction n; intros i I; [lia|].
 cbn [pass]. destruct (Nat.eqb_spec i n).
 - subst. destruct (d n); [|apply E;lia].
   transitivity (compute packedOp (g n) (pass splitOp g d b n)).
   + apply local_eq. intros j U. apply IHn.
     * intros k l K. apply D. lia.
     * intros. apply E. lia.
     * apply D; [lia|assumption].
   + symmetry. apply local_eq. auto.
 - apply IHn.
   + intros k l K. apply D. lia.
   + intros. apply E. lia.
   + lia.
Qed.
Definition validates o g n e w r a b :=
 ordered o n && ordered g n && covered o g n e &&
 check e n w r && rows o n a && rows g n b.
Theorem bind_transition o g n e w r a b :
 validates o g n e w r a b=true ->
 forall i, i<n ->
 a i=dense o n i /\ b i=dense g n i /\
 pass splitOp g (fun j=>mem j r) a n i=b i /\
 (mem i r=false -> b i=a i).
Proof.
 unfold validates. repeat rewrite andb_true_iff.
 intros [[[[[O G] C] W] A] B] i I.
 pose proof (order_ok _ _ G) as D.
 pose proof (rows_ok _ _ _ (order_ok _ _ O) A) as P.
 pose proof (rows_ok _ _ _ D B) as Q.
 assert (X:pass splitOp g (fun j=>mem j r) a n i=b i).
 { rewrite (pass_cache _ _ _ _ _ D P i I), (Q i I).
   exact (certified _ _ _ _ _ _ D (cover_ok _ _ _ _ C) W i I). }
 repeat split; auto. intro F. rewrite <- X. apply preserved; assumption.
Qed.
Print Assumptions bind_transition.
