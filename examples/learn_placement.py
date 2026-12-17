"""Fit a tiny contextual bandit on one-decision PlacementEnv episodes."""

from mabwiser.mab import MAB, LearningPolicy  # type: ignore[import-untyped]

from traffictwin.env import ExplicitTask, Scenario, grid_mobility, grid_rsus
from traffictwin.env.gymnasium_env import PlacementEnv


def controller(ingress: int) -> PlacementEnv:
    """A synthetic upload with enough slack for service but little for forwarding."""
    rsus = grid_rsus(4, 200)[:2]
    task = ExplicitTask(
        task_id="upload",
        vehicle_id="veh-0000",
        ingress=rsus[ingress].rsu_id,
        arrival_us=0,
        cycles=2_000_000,
        size_bytes=0,
        deadline_us=16_000,
    )
    return PlacementEnv(
        Scenario(
            name="placement-toy",
            description="One request at one of two roadside units.",
            duration_s=1,
            mobility=grid_mobility(vehicles=1, blocks=4, spacing_m=200, speed_m_s=10, duration_s=1),
            rsus=rsus,
            explicit_tasks=(task,),
        )
    )


def learn() -> list[int]:
    """Explore both arms in each context, then update from the learner's own actions."""
    envs = [controller(0), controller(1)]
    learner = MAB(arms=[0, 1], learning_policy=LearningPolicy.LinUCB(alpha=0.1), seed=7)
    for episode in range(8):
        env = envs[episode % 2]
        observation, _ = env.reset(seed=episode)
        context = [observation.tolist()]
        action = episode // 2 if episode < 4 else int(learner.predict(context))
        _, reward, terminated, truncated, _ = env.step(action)
        if not terminated or truncated:
            raise RuntimeError("expected exactly one placement decision")
        update = learner.fit if episode == 0 else learner.partial_fit
        update([action], [float(reward)], context)

    choices = []
    for env in envs:
        observation, _ = env.reset(seed=8)
        choices.append(int(learner.predict([observation.tolist()])))
        env.close()
    return choices


if __name__ == "__main__":
    print("Synthetic placement indices by ingress", learn())
