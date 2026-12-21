From Coq Require Import List Bool.
Import ListNotations.
Inductive F :=
| A | B | C | Neg (a:F) | Nand (a b:F) | And (a b:F) | Or (a b:F)
| Xor (a b:F) | Imp (a b:F) | Iff (a b:F).
Definition eqF : forall x y:F, {x=y}+{x<>y}.
Proof. decide equality. Defined.
Fixpoint sat (v:F->Prop) (f:F) : Prop :=
 match f with
 | A | B | C => v f
 | Neg x => ~ sat v x
 | Nand x y => ~ (sat v x /\ sat v y)
 | And x y => sat v x /\ sat v y
 | Or x y => sat v x \/ sat v y
 | Xor x y => (sat v x \/ sat v y) /\ ~(sat v x /\ sat v y)
 | Imp x y => sat v x -> sat v y
 | Iff x y => sat v x <-> sat v y
 end.
Inductive term :=
| Assume (i:nat) | Intro (a:F) (p:term) | Apply (p q:term)
| Pair (p q:term) | LeftP (p:term) | RightP (p:term)
| InL (p:term) (b:F) | InR (a:F) (q:term).
Fixpoint infer (g:list F) (t:term) : option F :=
 match t with
 | Assume n => nth_error g n
 | Intro a p => option_map (Imp a) (infer (a::g) p)
 | Apply p q =>
   match infer g p, infer g q with
   | Some (Imp a b),Some x => if eqF a x then Some b else None
   | _,_ => None end
 | Pair p q =>
   match infer g p, infer g q with
   | Some a,Some b => Some (And a b) | _,_ => None end
 | LeftP p => match infer g p with Some (And a _) => Some a | _ => None end
 | RightP p => match infer g p with Some (And _ b) => Some b | _ => None end
 | InL p b => option_map (fun a => Or a b) (infer g p)
 | InR a q => option_map (Or a) (infer g q)
 end.
Definition check (goal:F) (p:term) : bool :=
 match infer [] p with
 | Some x => if eqF x goal then true else false
 | None => false end.
Theorem context_sound (v:F->Prop) (p:term) :
 forall g z, infer g p = Some z -> Forall (sat v) g -> sat v z.
Proof.
 induction p as [n|a p IH|p P q Q|p P q Q|p IH|p IH|p IH b|a p IH];
 intros g z H E; simpl in H.
 - apply Forall_forall with (x:=z) in E; [exact E|eapply nth_error_In; exact H].
 - destruct (infer (a::g) p) as [x|] eqn:D; inversion H; subst.
   simpl. intro V. eapply IH; [exact D|constructor; assumption].
 - destruct (infer g p) as [f|] eqn:D; try discriminate.
   destruct f; try discriminate.
   destruct (infer g q) as [x|] eqn:T; try discriminate.
   destruct (eqF f1 x); try discriminate. subst x. inversion H; subst.
   specialize (P _ _ D E). simpl in P. apply P. exact (Q _ _ T E).
 - destruct (infer g p) as [x|] eqn:D; try discriminate.
   destruct (infer g q) as [y|] eqn:T; inversion H; subst.
   split; [exact (P _ _ D E)|exact (Q _ _ T E)].
 - destruct (infer g p) as [f|] eqn:D; try discriminate.
   destruct f; try discriminate. inversion H; subst. exact (proj1 (IH _ _ D E)).
 - destruct (infer g p) as [f|] eqn:D; try discriminate.
   destruct f; try discriminate. inversion H; subst. exact (proj2 (IH _ _ D E)).
 - destruct (infer g p) as [x|] eqn:D; inversion H; subst.
   left. exact (IH _ _ D E).
 - destruct (infer g p) as [x|] eqn:D; inversion H; subst.
   right. exact (IH _ _ D E).
Qed.
Theorem closed_sound : forall goal p, check goal p = true -> forall v, sat v goal.
Proof.
 intros goal p H v. unfold check in H.
 destruct (infer [] p) as [x|] eqn:D; try discriminate.
 destruct (eqF x goal); try discriminate. subst.
 eapply context_sound; [exact D|constructor].
Qed.
Example foedus : check (Imp (Imp (And A B) C) (Imp A (Imp B C)))
 (Intro (Imp (And A B) C) (Intro A (Intro B
 (Apply (Assume 2) (Pair (Assume 1) (Assume 0)))))) = true.
Proof. reflexivity. Qed.
Print Assumptions closed_sound.

(* A result must still hold in every current world compatible with the evidence. *)
Section Reuse.
Variable world : Type.
Variables identity dependencies versions admissible result : world -> Prop.
Definition eligible w := identity w /\ dependencies w /\ versions w /\ admissible w.
Variable env : world -> F -> Prop.
Variable premises : list F.
Variable claim : F.
Hypothesis evidence : forall w, eligible w -> Forall (sat (env w)) premises.
Hypothesis refinement : forall w, eligible w -> sat (env w) claim -> result w.
Theorem reuse_conditional : forall p w, infer premises p = Some claim ->
 eligible w -> result w.
Proof.
 intros p w H G. apply refinement; [exact G|].
 eapply context_sound; [exact H|apply evidence; exact G].
Qed.
End Reuse.
Print Assumptions reuse_conditional.
