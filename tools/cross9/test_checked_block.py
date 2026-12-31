"""Compare progressive outer checks with frozen repair, including contradictory parity."""
import unittest

from stream import checked_block, np, physical
import cross_outer as outer


class CheckedBlockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.edition, cls.first, cls.depth = 41, 7, 2
        rng = np.random.default_rng(12)
        sources = []
        cls.expected = {}
        for slot in outer.source_slots(cls.depth):
            group, row = divmod(slot, physical.N)
            payload = rng.bytes(physical.SIZE)
            header = outer.head(cls.edition, cls.first + group, row)
            sources.append(payload + physical.crc(header + payload))
            cls.expected[(cls.first + group) * physical.K + row] = payload
        data = np.frombuffer(b''.join(sources), np.uint8).reshape(len(sources), -1)
        cls.packets = {}
        for slot, word in enumerate(physical.dot(outer.generator(cls.depth), data)):
            group, row = divmod(slot, physical.N)
            packet = outer.head(cls.edition, cls.first + group, row) + word.tobytes()
            cls.packets[slot] = packet + physical.crc(packet)

    def check(self, packets):
        got = checked_block(packets, self.edition, self.first, self.depth)
        self.assertEqual(got, outer.decode_block(packets, self.edition, self.first, self.depth))
        return got

    def test_all_source_with_any_parity_order_or_no_parity(self):
        self.assertEqual(self.check(dict(reversed(self.packets.items()))), self.expected)
        sources = {s: self.packets[s] for s in outer.source_slots(self.depth)}
        self.assertEqual(self.check(sources), self.expected)
        self.assertEqual(self.check({**sources, physical.K: self.packets[physical.K]}), self.expected)

    def test_missing_source_with_and_without_enough_parity(self):
        packets = dict(self.packets)
        del packets[0]
        self.assertEqual(self.check(packets), self.expected)
        direct = {s: w for s, w in packets.items() if s % physical.N < physical.K}
        self.assertEqual(len(self.check(direct)), len(self.expected) - 1)

    def test_wrong_slot_identity_source_crc_and_contradictory_parity(self):
        with self.assertRaisesRegex(ValueError, 'outside outer block'):
            self.check({**self.packets, self.depth * physical.N: self.packets[0]})
        with self.assertRaisesRegex(ValueError, 'identity or CRC'):
            self.check({**self.packets, 0: self.packets[1]})
        for slot, message in ((0, 'source CRC'), (physical.K, 'parity inconsistent')):
            body = bytearray(self.packets[slot][:-4])
            body[10] ^= 1
            packet = bytes(body) + physical.crc(body)
            with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, message):
                self.check({**self.packets, slot: packet})
