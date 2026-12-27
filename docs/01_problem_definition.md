# 1. The optimization problem (Task 2)

## Setting

* A building with floors `F = {0, …, N-1}` (default `N = 20`, floor 0 = lobby) and height `h` per floor.
* A set of cars `E = {1, …, K}` (default `K = 4`), each with capacity `Q` persons, maximum speed `v_max`,
  acceleration/deceleration `a`, door opening/closing times `t_o`, `t_c`, per-person boarding/alighting
  times `t_b`, `t_a`, and minimum dwell `t_d`.
* **Destination dispatch**: a passenger `i` enters a call `(τ_i, s_i, d_i)` at time `τ_i`. That is the
  current floor `s_i` and the destination `d_i ≠ s_i`. The call is made on a keypad, card reader or app.
  The system must *immediately* tell the passenger which car to take. That answer cannot be changed later,
  because the passenger walks to that car.

## Decision variables

For every call `i`, at time `τ_i` (online, without knowing future calls):

* `x_i ∈ E`: the car assigned to `i`.
* the updated **stop plan** of car `x_i`: an ordered sequence of stops `(f_1, P_1, D_1), (f_2, P_2, D_2), …`,
  where `P_k`/`D_k` are the passengers boarding/alighting at floor `f_k`.

## Objective

Minimise the total **journey time**, from the moment of the call until arrival at the destination:

```
            min  Σ_i  J_i ,     J_i = A_i − τ_i  =  (B_i − τ_i)  +  (A_i − B_i)
                                                   wait W_i        ride R_i
```

`B_i` = boarding time (car doors open at `s_i`) and `A_i` = arrival time (doors open at `d_i`).

## Constraints

1. Each call is assigned to exactly one car, at the moment it is made (no re-assignment).
2. Precedence: in a car's plan, `i` is picked up at `s_i` before being dropped at `d_i`.
3. Capacity: at every moment the number of passengers in a car is at most `Q`, and their weight is at most the car's limit.
   Weights are not known in advance, so the planner uses a slightly smaller, weight-safe number of people
   ([details](04_allocation_algorithm.md#insertion-search)).
4. Physics: motion follows a trapezoidal velocity profile (|v| ≤ v_max, |acc| = a). A moving car can
   only stop at a floor it can still brake for; otherwise it overshoots and comes back.
5. Door/dwell timing: at a stop, doors open (`t_o`), passengers alight then board
   (`max(t_d, n_a·t_a + n_b·t_b)`), and doors close (`t_c`). A call made while the doors are closing at
   the passenger's floor re-opens them.
6. *(optional, `monotone_ride`)* A passenger never rides in the direction opposite to their destination.

## Why this is hard, and what we solve online

The offline problem (all calls known in advance) is a dial-a-ride / multi-vehicle pickup-and-delivery
problem with capacities. It is NP-hard. Online, the future is unknown, and every decision is final.
At each call we therefore solve the **one-step problem exactly**:

```
   (x_i, plan) = argmin over cars e and insertion positions of the new pickup/drop-off in e's plan
                 of   ΔC_e  =  C_e(plan with i) − C_e(current plan)
```

`C_e(plan)` is the total cost of every passenger currently assigned to car `e`. It is computed by
simulating the plan forward with the exact kinematic and door model:

```
C_e = Σ_{p ∈ e} [ w_w·W_p + w_r·R_p + λ·max(0, W_p − W_max)² ]  +  μ·T_end(e)
```

* `w_w = w_r = 1` gives exactly the assignment's objective: the sum of journey times.
* The fairness term (`λ`, `W_max`) discourages letting a few passengers wait very long (starvation).
* The look-ahead term `μ·T_end` charges the time at which the car becomes free again. That free time
  is spare capacity for **future** calls that the online algorithm cannot see yet. `μ` grows with the load:
  `μ = 0.1 + 0.2 · (calls per minute per car)`.

Solving each step exactly does not make the whole result optimal, because the future calls are unknown.

A second decision belongs to the building: **where idle cars wait** for the next call. It does not change the objective, but it has a
large effect on the waiting time ([parking](04_allocation_algorithm.md#parking)).

The parameters (`λ = 0.05`, `W_max = 60 s` and the two numbers in `μ`) were chosen by simulation. The method is described in
[`04_allocation_algorithm.md`](04_allocation_algorithm.md), the results are in [`07_results.md`](07_results.md).
