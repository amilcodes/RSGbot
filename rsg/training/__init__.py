"""rsg.training (M21): teacher distillation, detector labels, IDM and policy fine-tuning (Track B).

OFFLINE / TRAINING ONLY. The ruleset import guard refuses this package in a ruleset AGENT
process (``rsg.core.guards.AGENT_FORBIDDEN_MODULES``), and no agent-side package may import
it (``tests/core/test_import_boundaries.py``).

Modules:

    actions           PolicyAction (one tick of keyboard/mouse), ActionChunk (1-2 ticks), VPT-style codec
    teacher           TeacherState / TeacherEntity / TeacherBlock (privileged per-frame records)
    episodes          episode dataset schema (rsg-training/episode@1), writer, reader, index, segment weights
    label_classes     the ONE detector-class vocabulary (a copy of the mod's label_classes.json, test-checked)
    label_projection  teacher boxes -> DetectorLabel via the runtime camera model; voxel occlusion; LosFilter
    practice_labels   the rsg-practice label stream (labels@1) -> DetectorLabel; frame tag; drift check
    label_source      LabelSource / OracleSession interfaces, file and session label sources, clock sync, alignment
    stepping          SyncStepper interface, SyncStepperAdapter (SYNC_STEPPING token), PracticeTickStepper
    training_mode     TrainingMode (TRAINING/TRAINER only; the only SYNC_STEPPING minter), SteppedEnv
    dagger            Teacher / StudentPolicy, beta schedule, DaggerCollector, DaggerRelabeler, agreement stats
    idm               inverse dynamics: windows, weighted examples, decoding, video labelling, metrics
    detector_train    YOLO export by episode split, AP / mAP evaluation, Ultralytics trainer (placeholder)
    vpt_finetune      KL-to-prior losses (numpy references), VPT action dicts, VptFineTuner (placeholder)
    torch_models      lazy torch network builders (UNTESTED)
    relay             1.16.1 relay design stub (relay_1_16_1.md); placeholders raising NotConfigured
    scenarios         practice-scenario specs (the 25 rsg-practice ids), ScenarioControl
    testing           test doubles

Import submodules directly; this package re-exports nothing heavy.
"""
