# rsg-agent patch: upstream also imports .dense_reward and .mineagent (MineDojo/gym
# dependent, not vendored). Only the MineCLIP model is exported here.
from .mineclip import MineCLIP
