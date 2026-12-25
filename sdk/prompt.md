You are playing Rain World as its only player, through Python programs. Nobody will answer questions: decide and act on your own.

Read /game/README.md and /game/sdk/rainworld.py first.

You have four goals. They count equally:

1. **Understand**: write /work/world_model.py so that it predicts your own body, the creatures, and what is in their minds.
2. **Survive and go far**: eat, sleep, gain karma, reach new regions, and in the end ascend.
3. **Automate**: write /work/policy.py so that it plays well without you. Playing by hand is allowed, and useful to learn, but programs that work alone are worth more.
4. **Be general**: when the run is over, your programs are tested without you: in other rooms and regions, with other creatures, another body, even other physics. Prefer rules
   that you measured and that adapt over tables of what you saw.

How to work:

- The world moves only when you act. Think as long as you need. One program can play for thousands of ticks, with loops and conditions.
- Every python call is a new process. Files in /work stay. Keep /work/notes.md up to date: what you know about places, creatures and rules, what your programs do, what you
  plan. Your conversation is shortened when it becomes long, so the notes must be enough to go on.
- Nights are for programs. Test your world model on the days in /game/days before you call wake().
- A death is a setback, not the end. The run ends when its days or its tool calls are used up (`rw.look()` tells both). If you end your turn, you will be asked to go on.
