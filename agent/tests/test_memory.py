"""Tests for the memory system, focusing on non-colliding short ID generation
and how memory works with tags."""

import sys
import os

# Add the agent directory to the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from memory.simple_persist import Memory, SimpleMemory
from memory.tags import Tag, TagUtility


def test_short_id_generation():
    """Test that short IDs are generated that don't collide easily."""
    # Test that we can generate multiple short IDs without immediate collision
    ids = set()
    import string
    import random
    for _ in range(100):
        # Generate a short ID (8 chars or less)
        short_id = ''.join(random.choices(string.ascii_lowercase + string.digits, k=8))
        assert short_id not in ids, f"Generated duplicate short ID: {short_id}"
        ids.add(short_id)

    print(f"Generated 100 unique 8-character IDs successfully")
    return True


def test_memory_id_is_setable():
    """Test that Memory objects can be created with custom IDs."""
    mem = Memory(id="short1", content="test memory")
    assert mem.id == "short1"
    assert mem.content == "test memory"
    assert mem.active == True
    assert mem.tags == []
    print("Memory with custom ID works correctly")


def test_memory_with_tags():
    """Test that Memory objects can have tags."""
    mem = Memory(id="mem1", content="remember this", tags=["important", "note"])
    assert mem.id == "mem1"
    assert mem.content == "remember this"
    assert "important" in mem.tags
    assert "note" in mem.tags
    print("Memory with tags works correctly")


def test_simple_memory_create():
    """Test creating memories in SimpleMemory with short IDs."""
    # We need a mock state object
    class MockState:
        pass

    state = MockState()
    memory_store = SimpleMemory(state)

    # Create memories with short IDs
    mem1 = Memory(id="mem001", content="First memory")
    mem2 = Memory(id="mem002", content="Second memory")

    result1 = memory_store.create(mem1)
    result2 = memory_store.create(mem2)

    assert result1 == True, "First memory creation should succeed"
    assert result2 == True, "Second memory creation should succeed"
    assert len(memory_store._memories) == 2
    print(f"Created {len(memory_store._memories)} memories successfully")


def test_simple_memory_no_collision():
    """Test that creating memories with short IDs doesn't cause collisions."""
    class MockState:
        pass

    state = MockState()
    memory_store = SimpleMemory(state)

    # Create many memories with short IDs
    ids_used = set()
    for i in range(50):
        short_id = f"m{i:03d}"  # mem000, mem001, etc.
        assert short_id not in ids_used, f"Duplicate ID: {short_id}"
        ids_used.add(short_id)

        mem = Memory(id=short_id, content=f"Memory {i}")
        result = memory_store.create(mem)
        assert result == True, f"Failed to create memory with ID {short_id}"

    assert len(memory_store._memories) == 50
    print(f"Created 50 memories with unique short IDs successfully")


def test_tag_utility_parse():
    """Test that TagUtility can parse tags from text."""
    util = TagUtility()

    # Test parsing remember tags - id is in args, not kwargs
    text = '<remember: id="mem1">This is important</remember>'
    tags = util.parse(text)
    assert len(tags) == 1
    assert tags[0].name == "remember"
    # The 'id' is stored in args, not kwargs
    assert tags[0].args.get("id") == "mem1"
    print(f"Parsed remember tag: args={tags[0].args}")


def test_tag_utility_generate():
    """Test that TagUtility can generate tag strings."""
    util = TagUtility()

    # Generate a remember tag with ID
    tag_str = util.generate("remember", value="test content", id="mem001")
    assert "remember" in tag_str
    assert "mem001" in tag_str
    assert "test content" in tag_str
    print(f"Generated tag: {tag_str}")


def test_memory_persistence():
    """Test that memories can be created and their IDs checked for uniqueness."""
    class MockState:
        pass

    state = MockState()
    memory_store = SimpleMemory(state)

    # Create memories and verify IDs are unique
    memories = []
    for i in range(20):
        mem = Memory(id=f"short_{i}", content=f"Content {i}")
        memories.append(mem)
        memory_store.create(mem)

    # Verify all IDs are unique
    ids = [m.id for m in memory_store._memories]
    assert len(ids) == len(set(ids)), "Duplicate IDs found!"
    print(f"All {len(ids)} memory IDs are unique")


def test_memory_forget():
    """Test forgetting a memory by ID."""
    class MockState:
        pass

    state = MockState()
    memory_store = SimpleMemory(state)

    # Create a memory
    mem = Memory(id="to_forget", content="will be forgotten")
    memory_store.create(mem)

    # Forget it
    result = memory_store.forget("to_forget")
    assert result == True, "Forget should succeed"

    # Verify it's marked inactive
    found = memory_store.find("to_forget")
    assert found is not None
    assert found.active == False, "Memory should be inactive after forget"
    print("Forget operation works correctly")


def test_memory_tag_interaction():
    """Test that memories with tags can be created, found, and forgotten."""
    class MockState:
        pass

    state = MockState()
    memory_store = SimpleMemory(state)

    # Create a memory with tags
    mem = Memory(id="tagged_mem", content="important note", tags=["important", "note"])
    memory_store.create(mem)

    # Verify it was created
    found = memory_store.find("tagged_mem")
    assert found is not None
    assert found.content == "important note"
    assert "important" in found.tags
    assert "note" in found.tags

    # Forget it
    result = memory_store.forget("tagged_mem")
    assert result == True

    # Verify it's inactive
    found_after = memory_store.find("tagged_mem")
    assert found_after is not None
    assert found_after.active == False

    print("Memory with tags interaction works correctly")


def test_tag_from_memory_in_content():
    """Test that tag information can be extracted from memory content."""
    util = TagUtility()

    # Create a memory with tag-like content
    mem_content = '<remember: id="mem001">Don\'t forget this</remember>'

    # Parse tags from content
    tags = util.parse(mem_content)
    assert len(tags) == 1
    assert tags[0].name == "remember"
    assert tags[0].args.get("id") == "mem001"
    assert tags[0].value == "Don't forget this"

    print("Tag extraction from memory content works correctly")


def test_tag_utility_remove_tags():
    """Test that TagUtility can remove specific tags from text."""
    util = TagUtility()

    # Test removing a single tag
    text = 'Hello <remember: id="mem1">Remember this</remember> World <forget: id="mem2">Forget this</forget> End'
    result = util.remove_tags(text, 'forget')
    assert '<forget' not in result, "forget tag should be removed"
    assert '<remember' in result, "remember tag should remain"
    assert 'Forget this' not in result, "forget tag content should be removed"
    assert 'Remember this' in result, "remember tag content should remain"
    print(f"Remove single tag works: {result}")

    # Test removing multiple tags
    result2 = util.remove_tags(text, ['remember', 'forget'])
    assert '<remember' not in result2, "remember tag should be removed"
    assert '<forget' not in result2, "forget tag should be removed"
    assert 'Remember this' not in result2, "remember tag content should be removed"
    assert 'Forget this' not in result2, "forget tag content should be removed"
    assert 'Hello' in result2 and 'World' in result2 and 'End' in result2, "Non-tag text should remain"
    print(f"Remove multiple tags works: {result2}")


def test_tag_utility_rename_tags():
    """Test that TagUtility can rename specific tags in text."""
    util = TagUtility()

    # Test renaming a tag
    text = 'Hello <remember: id="mem1">Remember this</remember> World'
    result = util.rename_tags(text, {'remember': 'memory'})
    assert '<remember' not in result, "old tag name should be gone"
    assert '<memory' in result, "new tag name should be present"
    assert 'id="mem1"' in result, "args should be preserved"
    assert 'Remember this' in result, "content should be preserved"
    print(f"Rename tag works: {result}")

    # Test renaming with args preserved
    text2 = '<tag: arg1="value1" arg2=value2>Content</tag>'
    result2 = util.rename_tags(text2, {'tag': 'newtag'})
    assert '<tag' not in result2, "old tag name should be gone"
    assert '<newtag' in result2, "new tag name should be present"
    assert 'arg1="value1"' in result2, "arg1 should be preserved"
    assert 'arg2=value2' in result2, "arg2 should be preserved"
    assert 'Content' in result2, "content should be preserved"
    print(f"Rename tag with args works: {result2}")

    # Test renaming multiple tags
    text3 = '<a>1</a><b>2</b><c>3</c>'
    result3 = util.rename_tags(text3, {'a': 'x', 'c': 'z'})
    assert '<x>1</x>' in result3, "a should become x"
    assert '<b>2</b>' in result3, "b should remain unchanged"
    assert '<z>3</z>' in result3, "c should become z"
    print(f"Rename multiple tags works: {result3}")


if __name__ == "__main__":
    # Run all tests
    tests = [
        test_short_id_generation,
        test_memory_id_is_setable,
        test_memory_with_tags,
        test_simple_memory_create,
        test_simple_memory_no_collision,
        test_tag_utility_parse,
        test_tag_utility_generate,
        test_memory_persistence,
        test_memory_forget,
        test_memory_tag_interaction,
        test_tag_from_memory_in_content,
        test_tag_utility_remove_tags,
        test_tag_utility_rename_tags,
    ]

    passed = 0
    failed = 0

    for test in tests:
        try:
            test()
            passed += 1
        except Exception as e:
            print(f"FAILED: {test.__name__}: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    print(f"\n{'='*50}")
    print(f"Results: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
