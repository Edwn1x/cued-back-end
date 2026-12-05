"""The first goal question lists several form goals as a list.

Replayed 2026-12-05 for someone who checked every box (as Grace, u106, did): "You put down fat loss and muscle
building and strength and general fitness and endurance on the form." Two goals keep the founder's wording.
"""
from types import SimpleNamespace as NS


def test_one_two_and_many_goals():
    import goal_first
    two = goal_first.hook_texts(NS(name="Jordan", goal="muscle_building,strength"), "muscle_building,strength")[1]
    assert "muscle building and strength on the form" in two
    five = "fat_loss,muscle_building,strength,general_fitness,endurance"
    many = goal_first.hook_texts(NS(name="Grace", goal=five), five)[1]
    assert "fat loss, muscle building, strength, general fitness and endurance on the form" in many
    assert " and muscle building and " not in many
    one = goal_first.hook_texts(NS(name="Sam", goal="fat_loss"), "fat_loss")[1]
    assert "fat loss on the form" in one and "fat loss and" not in one
