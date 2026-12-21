From Coq Require Import List Bool PeanoNat.
Import ListNotations.
Definition edge := (nat * nat)%type.
Definition graph := list edge.
Inductive path (g:graph) (s:nat) : nat -> Prop :=
| start : path g s s
| step : forall x y, path g s x -> In (x,y) g -> path g s y.

Definition mem (x:nat) (xs:list nat) := existsb (Nat.eqb x) xs.
Lemma member x xs : mem x xs = true <-> In x xs.
Proof.
 unfold mem. rewrite existsb_exists. split.
 - intros [y [H E]]. apply Nat.eqb_eq in E. now subst.
 - intro H. exists x. split; [exact H|apply Nat.eqb_refl].
Qed.
Definition edge_dec : forall a b:edge, {a=b}+{a<>b}.
Proof. unfold edge. decide equality; apply Nat.eq_dec. Defined.
Definition has (e:edge) (g:graph) := if in_dec edge_dec e g then true else false.
Definition vertices s (w:graph) := s::map (@snd nat nat) w.
(* Reverse discovery order. Every parent must already be justified in the tail. *)
Fixpoint valid (g:graph) (s:nat) (w:graph) : bool :=
 match w with
 | [] => true
 | (x,y)::t => has (x,y) g && mem x (vertices s t) &&
                negb (mem y (vertices s t)) && valid g s t
 end.
Definition closed (g:graph) (r:list nat) :=
 forallb (fun e => implb (mem (fst e) r) (mem (snd e) r)) g.
Definition check (g:graph) s w (r:list nat) :=
 valid g s w && closed g r &&
 forallb (fun x => mem x r) (vertices s w) &&
 forallb (fun x => mem x (vertices s w)) r.
Lemma justified g s w : valid g s w = true ->
 forall z, In z (vertices s w) -> path g s z.
Proof.
 induction w as [|[x y] t IH]; intros H z Z.
 - simpl in Z. destruct Z as [E|[]]. subst. constructor.
 - cbn [valid] in H. repeat rewrite andb_true_iff in H.
   destruct H as [[[D P] _] T]. apply member in P.
   simpl in Z. destruct Z as [E|[E|Z]].
   + subst. constructor.
   + subst z. eapply step with (x:=x); [exact (IH T x P)|].
     unfold has in D. destruct (in_dec edge_dec (x,y) g); [assumption|discriminate].
   + apply IH; [assumption|right; exact Z].
Qed.
Theorem exact_reach g s w r : check g s w r = true ->
 forall z, In z r <-> path g s z.
Proof.
 unfold check, closed. repeat rewrite andb_true_iff.
 intros [[[V C] L] R] z. rewrite forallb_forall in C,L,R. split.
 - intro Z. apply (justified g s w V z). apply member. exact (R z Z).
 - intro Z. induction Z as [|x y _ IH E].
   + apply member. apply L. left. reflexivity.
   + specialize (C (x,y) E). cbn [fst snd] in C.
     apply member in IH. rewrite IH in C. apply member. exact C.
Qed.
Print Assumptions exact_reach.
