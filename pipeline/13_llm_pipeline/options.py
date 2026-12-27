# -*- coding: utf-8 -*-
"""observation 기반 행동 후보 생성 (DPO 수집용: 거리/무게 제약으로 필터링하지 않음)"""

import random


def generate_action_candidates(observation, rng=None):
    """rng: random.Random 객체. 넘기면 셔플 순서가 seed로 재현됨."""
    candidates = []

    current_near = observation.get("near")
    visible_items = observation.get("visible", [])
    inventory = observation.get("inventory", [])

    doors = [it for it in visible_items if "leads_to" in it]
    drawers = [it for it in visible_items if "state" in it and "leads_to" not in it]
    furnitures = [it for it in visible_items
                  if "state" not in it and "leads_to" not in it and "weight" not in it and "label" not in it]
    pickables = [it for it in visible_items if "weight" in it]

    held_items = [it["id"] for it in inventory]
    keys_in_inv = [i for i in held_items if "key" in i]

    # MoveTo
    for target in doors + drawers + furnitures:
        if target["id"] != current_near:
            candidates.append(f"MoveTo({target['id']})")
        if "leads_to" in target:
            candidates.append(f"MoveTo({target['leads_to']})")

    # PickUp
    for item in pickables:
        if item["id"] not in held_items:
            candidates.append(f"PickUp({item['id']})")

    # Open
    for target in doors + drawers:
        candidates.append(f"Open({target['id']})")

    # Unlock
    for door in doors:
        for key in keys_in_inv:
            candidates.append(f"Unlock({door['id']}, {key})")

    # Put
    for h_item in held_items:
        for target in furnitures + drawers:
            candidates.append(f"Put({h_item}, {target['id']})")

    candidates.append("Done()")
    candidates = list(dict.fromkeys(candidates))  # 중복 제거 (순서 유지)
    (rng or random).shuffle(candidates)
    return candidates
