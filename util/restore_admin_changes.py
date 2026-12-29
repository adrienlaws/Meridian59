# Meridian 59, Copyright 1994-2026 Andrew Kirmse and Chris Kirmse.
# All rights reserved.
#
# This software is distributed under a license that is described in
# the LICENSE file that accompanies it.
#
# Meridian is a registered trademark.

"""Restore admin changes after a RecreateAll.

RecreateAll in kod/util/system.kod rebuilds the world from the code.
Decorations, loot tables, and other things that admins changed by hand are
lost.  This script compares a save from before the recreate with a save from
after it.  It lists what changed and writes the admin commands to restore it.

Run the python commands in run/server.  Type the rest in the server console.

1. Log everyone off
2. Save the game.  This save is <before>, such as savegame/gameuser.1798650912
       save game
3. Write prepare.txt
       python ../../util/restore_admin_changes.py prepare <before>
4. Keep the old loot tables, other lists, and chests in memory
       read prepare.txt
5. Recreate the world
       send object 0 RecreateAll
6. Wait for "Successful recreate!" in the debug log and save again.  This save
   is <after>
       save game
7. List the changes in report.csv
       python ../../util/restore_admin_changes.py report <before> <after>
8. Write restore.txt
       python ../../util/restore_admin_changes.py restore <before> <after>
9. Restore the changes
       read restore.txt
10. Save again and repeat step 7 with that save as <after> to check the result.
    Add another file name at the end, such as check.csv

Things that can go wrong:
- restore.txt can undo a change in the code.  A loot table that was updated in
  the code since the last recreate looks the same as one that an admin changed.
  Look for those in report.csv before step 9 and delete their commands from
  restore.txt
- Object numbers change when the server saves or collects garbage.  Start again
  from step 2 if that happens before step 4.  Start again from step 6 if it
  happens before step 9.  The log shows both
- The server clears the lists and chests of step 4 at midnight in the game.
  Finish step 6 before that

Type "reload game 1798650912" to go back to the save from step 2.

Types of changes:
  objects  Decorations, lights, chests, monsters, and NPCs
  removed  Objects that admins had deleted and the recreate brought back.  New
           objects in the code look the same.  restore.txt deletes both
  looks    Light, music, floors, walls, and textures of a room
  spawns   Monsters and items that spawn in a room
  loot     Loot tables
  rooms    Exits, sounds, flags, and other room settings
  rules    Game settings, item attributes, skills, spells, monster AI, speech,
           quests, factions, and shops
  play     Changes from normal play and anything placed after the recreate.
           report.csv lists them but restore.txt leaves them alone

Add --types or --rooms to step 8 to restore only some of the changes.  For
example, the decorations and lights in the streets of Tos (room 50):
       --types objects looks --rooms 50

Step 8 prints what the script can't restore, such as the steps of a quest.  Do
those by hand.  Rented rooms are left alone because RecreateAll keeps them.
Settings that change all the time are ignored.  See PLAY_SETTINGS

On Linux use python3 and the maintenance port.  Step 9 doesn't work there
because the port refuses "create object".  Use the admin console in the client
(Shift+4) for that step.

Step 7 also works without a recreate.  Use a save from a new server with the
same code as <after> to list everything that admins changed.

Each gameuser file needs its striings and dynarscs files next to it.  The
script also reads the kod directory of this repository.
"""

import argparse
import csv
import re
import struct
import sys
import textwrap
from array import array
from collections import Counter, namedtuple
from functools import lru_cache
from pathlib import Path

KOD_DIR = Path(__file__).resolve().parent.parent / 'kod'

RESTORED_TYPES = (
    'objects', 'removed', 'looks', 'spawns', 'loot', 'rooms', 'rules')
ALL_TYPES = (*RESTORED_TYPES, 'play')

# Objects that come and go during play.  Subclasses count too.  Names with a
# dot only count for that room or class.  The tables below have them too
TEMPORARY_CLASSES = {
    'activewallelement', 'avarnode', 'corpsenode', 'corpseportal', 'deadbody',
    'deadlich', 'factiontroop', 'feynode', 'fogcloud', 'ghostitem',
    'groundwormtrailclump', 'item', 'kocatancaptainevil',
    'kocatancaptaingood', 'listener', 'livingstatue', 'logoffghost',
    'necropolisportal', 'passivewalloffire', 'passivewalloflightning',
    'player', 'sporecloud', 'wanderer', 'forgottentoo.statue',
    'kocatanhall.statue', 'outdoorsi9.mananode', 'outdoorsi9.portal',
    'tosforgotten.statue'}

# These are random for every new monster
RANDOM_SETTINGS = {
    'piHit_points', 'piMax_hit_points', 'viDifficulty', 'viLevel'}

# Settings to ignore.  They change during play, are random, or come from the
# map file
PLAY_SETTINGS = RANDOM_SETTINGS | {
    # Objects
    'pbStuck', 'piAllegiance', 'piAmount_left', 'piAnim_speed',
    'piBirth_year', 'piDeath_year', 'piFlame_animation', 'piKarma_state',
    'piNext_num', 'piStartRow', 'piState', 'prPlayer_name', 'viEnd_frame',
    'viStart_frame', 'brazierswitch.pbIsLit', 'candelabra.pbIsLit',
    'flagpole.pbClaimable', 'flagpole.piFaction', 'flagpole.piGen_time',
    'flagpole.piTroopCap', 'fountain.pbIsLit', 'hellportal.piDest_col',
    'hellportal.piDest_room', 'hellportal.piDest_row',
    'kocatanshopkeeper.plFor_sale', 'lamp.pbIsLit', 'lamp.vrDesc',
    'mananode.vrDesc', 'news.plMessages', 'newslink.plWarnedList',
    'portal.pbAnimate', 'storagebox.pbLocked', 'storagebox.plPassive',
    'storagebox.viObject_flags', 'tombstone.vrDesc',
    # Monsters and NPCs
    'pbFirstAttack', 'piAnimation', 'piCol', 'piEnch_flags', 'piFine_col',
    'piFine_row', 'piHatred', 'piLastWelcomeTime', 'piMana', 'piMood',
    'piRow', 'piSpinAngle', 'piSpinDelay', 'piStateBump', 'piSweepCounter',
    'piWalkingEffort', 'plSpamList', 'prShieldOverlay',
    'barloqueclerk.piDayCounter', 'riijamonk.piDrawfx',
    # Rooms
    'pbOkay_To_Load', 'pbUser_in_room', 'piBulk_hold', 'piCols',
    'piDirectional_light', 'piFaren_Bonus', 'piHoursCounter',
    'piItem_gen_counter', 'piLastDoorOpen', 'piMonster_count',
    'piPortal_counter', 'piRoom_Karma', 'piRows', 'piSecurity',
    'piWeight_hold', 'plActive', 'plEnchantments', 'plPassive',
    'prBackground', 'duke5.prMusic', 'feyforest.prMusic',
    'feyforest.piInit_count_max', 'feyforest.piInit_count_min',
    'outdoorsh9.plYell_Zone', 'outdoorsi8.plYell_Zone',
    'sewerkinglair.plLooping_sounds', 'templeqor.plYell_Zone',
    # Rules
    'defile.plRecent', 'glowweapon.piLightLevel', 'nodeburst.plRecentCasters',
    'piAverage_spellpower', 'piCast_attempts', 'piCast_attempts_at_players',
    'piCast_successes', 'plDiscarded_Strings', 'reveal.piAdvance'}

# Monster and NPC settings for each type of change.  The rest counts as play,
# such as the state of a fight or a vote
MONSTER_SETTINGS = {
    'objects': {
        'pbDontDispose', 'pbIllusion', 'piBehavior', 'piColor_Translation',
        'piDefense', 'piDrawfx', 'piFace_translation', 'piHair_translation',
        'piMaxDamage', 'piMinDamage', 'piOffense', 'vbSummoned', 'viKarma',
        'viSpeed', 'viTreasure_type', 'vrDesc', 'vrIcon', 'vrName'},
    'rules': {
        'pbBeta', 'pbGiftGiving', 'pbGiftInGift', 'pbMax_Lock',
        'pcCostToWrap', 'pcTreasureItem', 'piBlindAttackChance',
        'piBlindCounterChance', 'piBlindDurationMax', 'piBlindDurationMin',
        'piDeathSequenceTimestep', 'piDrainAmount', 'piHoldAttackChance',
        'piHoldCounterChance', 'piHoldDurationMax', 'piHoldDurationMin',
        'piInitialRoomCost', 'piKeyCopyCosts', 'piNumberToWrap',
        'piOfficeDuration', 'piPerDayCost', 'piTiebreakerDuration',
        'piVotingDuration', 'plFor_sale', 'plResistances', 'plSquawks',
        'plWantedItems', 'viQuestID'}}

# NPC flag in piBehavior, from kod/include/blakston.khd
AI_NPC = 0x0000001

# Room flags that spells set for a while, from kod/include/blakston.khd
ROOM_SPELL_POWER_MODIFIED = 0x0100
ROOM_JIG = 0x4000
ROOM_NO_MOB_COMBAT = 0x8000
SPELL_FLAGS = ROOM_SPELL_POWER_MODIFIED | ROOM_JIG | ROOM_NO_MOB_COMBAT

# Room settings for each type of change.  Any other setting that all rooms have
# goes under 'rooms'
ROOM_SETTINGS = {
    'looks': {
        'piBaseLight', 'piDirectional_percent', 'piLightsTime',
        'piOutside_factor', 'plSector_changes', 'plSector_light_changes',
        'plTexture_changes', 'plWall_changes', 'prDJMusic', 'prMusic'},
    'spawns': {
        'pbGenerateMonsters', 'pbLoad_first_monster_only', 'piGen_percent',
        'piGen_Time', 'piGen_object_time', 'piGenTime', 'piInit_count_max',
        'piInit_count_min', 'piMonster_count_max', 'piReload_Wait_Time',
        'plBossTemplate', 'plBossTreasureTemplate', 'plFind', 'plGenerators',
        'plHardVentItems', 'plHenchmenTemplate', 'plItem_coords',
        'plMonsters', 'plObject_gen', 'plSkellyGenPoints',
        'plStatueLocations', 'plTreasuresList', 'plVentItems1',
        'plVentItems2'},
    'rooms': {
        'barloquejail.pbLocked', 'pbCeremonyHall', 'pbDoorDownActive',
        'pbPuzzle', 'pbRealDeath', 'pbRealdeath', 'pbSecondaryDoorEnabled',
        'piBrambleDamage', 'piBrambleHits', 'piConquer_delay',
        'piConquer_rent_delay', 'piResetHours', 'piSteps', 'plColNums',
        'plExitPossibilities', 'plFey_Forest', 'plGuild_doors', 'plRowNums',
        'prNewsball', 'viPermanent_flags', 'viTeleport_Col',
        'viTeleport_Row', 'viTerrain_Type', 'viTerrain_type', 'vrName'}}

# System object properties with the game rules
RULES = (
    'plBrains', 'plItem_Attributes', 'plSkills', 'plSpells',
    'plTreasure_types', 'poAssassin_game', 'poLibrary', 'poNecromancerBalance',
    'poNodeAttack', 'poParliament', 'poQuestEngine',
    'poRentableRoomMaintenance', 'poSettings', 'poTerritoryGame',
    'poTokenGame')

# Restore every setting of these rules
RULE_CLASSES = {
    'brain', 'itemattribute', 'settings', 'skill', 'spell', 'treasuretype'}

# Restore only these settings of the other rules.  The rest changes during play
RULE_SETTINGS = {
    # Library
    'piGenTimerLength', 'piMaxSignetNewbies', 'piMaxSignets',
    'piSignetChance', 'piSignetLock', 'plCommonFortunes', 'plFortunes',
    'plQuestDictionary', 'plQuestOfferClasses', 'plQuestRewards',
    'plRandomLib', 'plSpeechLib',
    # Necromancers
    'pbTeleportNumberItems', 'piAmuletPercentOfArtifacts',
    'piCriticalMassOfArtifacts', 'piGuildh15ContentsLimit',
    'piHuntBaseHungerGain', 'piNecBaseHungerGain', 'piPkHungerFactor',
    'piRechargeTime', 'piSteadyStateNumOfArtifacts', 'piSteadyStateTime',
    'piTargetPkPercentDueToScenario', 'piTeleportThresholdValue',
    'plAmuletLocations', 'plSwordLocations',
    # Attacks on mana nodes
    'pbAttackEnabled', 'pbMirianaAppears', 'pbMirianaPossessed',
    'pbXeoRespawn', 'piAttackDuration', 'piAttackFrequency',
    'piAttackIntensity', 'piLossDuration', 'piNumberOnForAttack',
    'piRandomNodes', 'piSeveredChance', 'plAttackableNodes',
    'plMirianaLocation', 'plMonsterGen',
    # Factions
    'pbHiddenSwitch', 'pbIntrigue_enable', 'piBalanceFactor', 'piClaimRetry',
    'piClaimTroopCap', 'piClaimTroopGenTime', 'piClaimWait',
    'piFlagItemGenTime', 'piGameMode', 'piMinAllies', 'piMinUsers',
    'piNonclaimTroopCap', 'piNonclaimTroopGenTime', 'plBarloqueRIDs',
    'plCorNothRIDs', 'plFlagRIDs', 'plJasperRIDs', 'plMarionRIDs',
    'plTokenRooms', 'plTosRIDs',
    # Quests
    'piActive', 'piDebug', 'piDefaultMaxNumberActive', 'piDefaultNPCModifier',
    'piDefaultNumPlayers', 'piDefaultPlayerRestrict',
    'piDefaultQuestNodeType', 'piDefaultQuestType',
    'piDefaultRescheduleChance', 'piDefaultTimeLimit',
    'piQuestDeadlineTimerDelay', 'piQuestHistoryRecentTime',
    'piQuestReservationLifetime', 'piQuestTimerDelay', 'plChessPieces',
    'plChessPiecesCaptured', 'plChessPiecesFiles', 'plChessPiecesRanks',
    'plDefaultCargoList', 'plDefaultMonsterList', 'plDefaultPenaltyList',
    'plDefaultPlayerRestrict2', 'plDefaultPrizeList', 'plDefaultQuestNodes',
    'plQuestNodeTemplates', 'plQuestTemplates',
    # Assassin game and rented rooms
    'pbAssassin_game_enabled', 'piGame_accept_max', 'piGame_accept_min',
    'piGame_day', 'piGame_wait_max', 'piGame_wait_min', 'piRentableDaysMax',
    'piWarningDaysThreshold',
    # System
    'pbLogoffPenaltyEnable', 'pbRecycleUsersEnabled',
    'pbRoomIllusionsEnabled', 'piLogoffPenaltyDecayTime',
    'piLogoffPenaltyEquivDeath', 'piMaintenance_delay', 'piServerFlags',
    'piServerPopDropThreshold', 'piServerPopMonitorInterval',
    'piServerPopulationPercentDrop', 'piServer_type', 'plBonusSpellpower',
    'plCargoTypes', 'plItemAttTreasure', 'vlLevelPoints'}

# Part of each list entry to ignore.  These are the active quests and the NPCs
# of a quest step
LEFT_OUT = {'plQuestTemplates': 5, 'plQuestNodeTemplates': 0}

# Room lists and the message that restores one entry
ROOM_LISTS = {
    'plSector_light_changes': 'SetSectorLight sector {} light_effect {}',
    'plSector_changes':
        'SetSector sector {} animation {} height {} speed int 0',
    'plTexture_changes': 'ChangeTexture id {} new_texture {} flags {}',
    'plWall_changes': 'AnimateWall wall {} animation {} first_group {}'
                      ' second_group {} speed {} passable {}'}

# A list changes during play if the code of the room has one of these words
CODE_WORDS = {
    'plSector_changes': '@SetSector|&MovingSector',
    'plTexture_changes': '@ChangeTexture',
    'plWall_changes': '@AnimateWall'}

# These change piBaseLight while they are in a room
LIGHT_CHANGERS = {
    'Darkness', 'DuskRat', 'Light', 'Shadowbeast', 'WallofFire',
    'WallofLightning'}

# Records in a gameuser file, from blakserv/savegame.h
SAVE_GAME_CLASS = 1
SAVE_GAME_RESOURCE = 2
SAVE_GAME_SYSTEM = 3
SAVE_GAME_OBJECT = 4
SAVE_GAME_LIST_NODES = 5

# The system object is always object 0
SYSTEM_ID = 0

# Tags of saved values, from include/bkod.h
TAG_NIL = 0
TAG_INT = 1
TAG_OBJECT = 2
TAG_LIST = 3
TAG_RESOURCE = 4
TAG_TIMER = 5
TAG_STRING = 9
TAG_CLASS = 10

# Values with these tags are the same in every save.  Objects, lists, and
# timers get new numbers
PLAIN_TAGS = {TAG_NIL, TAG_INT, TAG_RESOURCE, TAG_STRING, TAG_CLASS}

# Tags as written in admin commands
TAG_NAMES = {
    TAG_NIL: '$', TAG_INT: 'int', TAG_OBJECT: 'object', TAG_LIST: 'list',
    TAG_RESOURCE: 'resource', TAG_CLASS: 'class'}

NIL = TAG_NIL, 0

# A command file can't build a list because the server picks the number of each
# new list node.  Instead prepare adds the old lists to the recent casters of
# this spell.  That keeps them in memory until midnight in the game.  The spell
# only looks for players in there
HOLDING_SPELL = 'Nodeburst'

# Settings to pass to "create object" because the constructor needs them
CREATE_PARAMETERS = {
    'piNews': 'nid', 'piNode_Num': 'node_num', 'piShrine_Num': 'shrine_num'}

# An NPC has this in plWantedItems until a player returns its ring
SIGNET_RING = TAG_CLASS, 'SignetRing'

# Don't copy these to a new object.  The game sets them
GAME_SETTINGS = {'plWarnedList', 'poClaimer', 'poLastTread', 'poOwner'}

# Longest line to print.  The table has the full text
PRINTED_WIDTH = 150

# The renter is here because the game reuses the numbers of expired rooms
Room = namedtuple('Room', 'number renter')

# Objects are matched by these because their numbers change in every save.
# place is (angle, row, col, fine row, fine col)
Placed = namedtuple('Placed', 'class_name room place')

# Where a change is.  A room only has room, name, and number.  A rule only has
# name and number
Where = namedtuple('Where', 'room row col name number')

Change = namedtuple('Change', 'type where setting before now commands')


class Reader:
    """Read a save file from start to end."""

    def __init__(self, path, header):
        """Load a file.  Exit if it does not start with this header."""
        self.data = path.read_bytes()
        if not self.data.startswith(header):
            sys.exit(f'{path} is not a file this script can read')
        self.position = len(header)

    def read(self, layout):
        """Return the next values.  The layout is a struct format string."""
        values = struct.unpack_from('<' + layout, self.data, self.position)
        self.position += struct.calcsize('<' + layout)
        return values

    def number(self):
        """Return the next number."""
        return self.read('i')[0]

    def text(self, length):
        """Return the next text with this length."""
        return self.read(f'{length}s')[0].decode('latin-1')

    def name(self):
        """Return the next name.  Its length comes first."""
        return self.text(self.read('H')[0])

    def values(self, count):
        """Return the next raw 64-bit values."""
        return array('Q', self.read(f'{8 * count}s')[0])


class SavedGame:
    """A saved game with its objects, rooms, and game rules."""

    def __init__(self, gameuser):
        """Load a gameuser file with its striings and dynarscs files."""
        self.classes = {}
        self.objects = {}
        self.lists = None
        self.resource_names = {}
        self.texts = {}
        # The headers include the version of the file format
        self.read_gameuser(Reader(gameuser, b'V\x01\x00\x00\x00'))
        self.use_parent_names()
        self.setting_names = dict(self.classes.values())
        for tag, name, header, layout in (
                (TAG_STRING, 'striings', b'\x01\x00\x00\x00', 'ii'),
                (TAG_RESOURCE, 'dynarscs', b'RSC\x01\x01\x00\x00\x00', 'iii')):
            reader = Reader(gameuser.with_name(name + gameuser.suffix), header)
            for _ in range(reader.number()):
                number, *_, length = reader.read(layout)
                self.texts[tag, number] = reader.text(length)
        self.rooms = self.find_rooms()
        self.rules = {
            self.class_name(rule_id): rule_id
            for name in RULES for rule_id in self.system_objects(name)}
        self.rules['System'] = SYSTEM_ID

    def read_gameuser(self, reader):
        """Load everything up to the lists.  The rest is timers and users."""
        while True:
            record = reader.read('B')[0]
            if record == SAVE_GAME_CLASS:
                class_id, name = reader.number(), reader.name()
                properties = [reader.name() for _ in range(reader.number())]
                self.classes[class_id] = name, properties
            elif record == SAVE_GAME_RESOURCE:
                resource_id = reader.number()
                self.resource_names[resource_id] = reader.name()
            elif record == SAVE_GAME_SYSTEM:
                reader.number()
            elif record == SAVE_GAME_OBJECT:
                object_id, class_id, count = reader.read('iii')
                self.objects[object_id] = class_id, reader.values(count)
            elif record == SAVE_GAME_LIST_NODES:
                self.lists = reader.values(2 * reader.number())
                return
            else:
                sys.exit(f'Unknown record {record} in the gameuser file')

    def use_parent_names(self):
        """Spell each property name the way the topmost parent class does.

        Some classes use different capital letters for the same property.
        """
        names = {name.lower(): properties
                 for name, properties in self.classes.values()}
        for name, properties in names.items():
            first_names = {one.lower(): one for parent in class_family(name)
                           for one in names.get(parent, [])}
            properties[:] = [first_names[one.lower()] for one in properties]

    def value(self, raw):
        """Return the tag and data of a saved value.

        The data is the text of a string or the name of a class or resource.
        Resources made in the game don't have a name and keep their number.
        """
        tag, data = divmod(raw, 1 << 60)
        if data >= 1 << 59:
            data -= 1 << 60  # A negative number
        if tag == TAG_RESOURCE:
            data = self.resource_names.get(data, data)
        elif tag == TAG_STRING:
            data = self.texts[tag, data]
        elif tag == TAG_CLASS:
            data = self.classes[data][0]
        return tag, data

    def class_name(self, object_id):
        """Return the class name of an object."""
        return self.classes[self.objects[object_id][0]][0]

    def family(self, object_id):
        """Return the class of an object and its parents in lowercase."""
        return class_family(self.class_name(object_id))

    def properties(self, object_id):
        """Return the properties of an object by name."""
        class_id, values = self.objects[object_id]
        return dict(zip(self.classes[class_id][1], map(self.value, values)))

    def nodes(self, value):
        """Return the node number and value of each list entry."""
        nodes = []
        while value[0] == TAG_LIST:
            number = value[1]
            first, rest = self.lists[2 * number:2 * number + 2]
            nodes.append((number, self.value(first)))
            value = self.value(rest)
        return nodes

    def list_items(self, value):
        """Return the items of a list."""
        return [item for _, item in self.nodes(value)]

    def comparable(self, value):
        """Return a value that can be compared with one from another save.

        A list becomes its items and an object becomes its class name.  Timers
        are all the same.
        """
        tag, data = value
        if tag == TAG_LIST:
            data = tuple(map(self.comparable, self.list_items(value)))
        elif tag == TAG_OBJECT:
            data = self.class_name(data)
        elif tag not in PLAIN_TAGS:
            data = None
        return tag, data

    def entries(self, name, value):
        """Return the entries of a list that can be compared."""
        entries = []
        for item in self.list_items(value):
            entry = self.comparable(item)
            if name in LEFT_OUT:
                parts = list(map(self.comparable, self.list_items(item)))
                parts[LEFT_OUT[name]] = NIL
                entry = TAG_LIST, tuple(parts)
            if is_compared(name, entry):
                entries.append(entry)
        return tuple(entries)

    def settings(self, object_id):
        """Return the settings of an object that can be compared."""
        settings = {}
        for name, value in self.properties(object_id).items():
            if value[0] == TAG_LIST:
                settings[name] = TAG_LIST, self.entries(name, value)
            elif name == 'piRoom_Flags':
                settings[name] = TAG_INT, value[1] & ~SPELL_FLAGS
            elif value[0] in PLAIN_TAGS:
                settings[name] = value
        return settings

    def shown(self, value):
        """Return a value as readable text."""
        tag, data = value
        if tag == TAG_LIST:
            return f'[{" ".join(map(self.shown, data))}]'
        if is_custom_text('', value):
            # Some consoles can't print every character
            return ascii(self.texts.get(value, data))
        return 'NIL' if tag == TAG_NIL else str(data)

    def system_objects(self, name):
        """Return the object numbers in a property of the system object."""
        value = self.properties(SYSTEM_ID).get(name, NIL)
        items = self.list_items(value) or [value]
        return [data for tag, data in items if tag == TAG_OBJECT]

    def holding_spell(self):
        """Return the object number of HOLDING_SPELL."""
        return next(spell_id for spell_id in self.system_objects('plSpells')
                    if self.class_name(spell_id) == HOLDING_SPELL)

    def find_rooms(self):
        """Return the object number of each room."""
        rooms = {}
        for room_id in self.system_objects('plRooms'):
            room = self.properties(room_id)
            tag, renter = room.get('poRenter', NIL)
            if tag != TAG_NIL:
                # The resource number of a player name never changes
                renter = self.properties(renter)['vrName'][1]
            rooms[Room(room['piRoom_num'][1], renter)] = room_id
        return rooms

    def contents(self, room):
        """Return the place of each object in a room.

        The oldest objects come first.
        """
        found = {}
        properties = self.properties(self.rooms[room])
        for name in 'plPassive', 'plActive':
            # Rooms list the newest object first
            for node in reversed(self.list_items(properties[name])):
                (_, object_id), *place = self.list_items(node)
                found[object_id] = tuple(data for _, data in place[:5])
        return found

    def is_temporary(self, room, object_id):
        """Return whether an object comes and goes during play.

        Monsters do unless they are NPCs or an admin placed them.
        """
        family = self.family(object_id)
        temporary = is_listed(
            TEMPORARY_CLASSES, self.family(self.rooms[room]), family)
        if temporary or 'monster' not in family:
            return temporary
        monster = self.properties(object_id)
        return not (monster['piBehavior'][1] & AI_NPC
                    or monster['pbDontDispose'][1])

    def lasting_objects(self, rooms):
        """Return the objects in these rooms that are not temporary."""
        found = {}
        for room in rooms:
            for object_id, place in self.contents(room).items():
                if not self.is_temporary(room, object_id):
                    if 'storagebox' in self.family(object_id):
                        place = 0, *place[1:]  # RecreateAll resets the angle
                    found[object_id] = Placed(
                        self.class_name(object_id), room, place)
        return found


@lru_cache(maxsize=None)
def read_sources():
    """Return the parent and source code of each class.

    The class names are lowercase.
    """
    sources = {}
    for path in KOD_DIR.rglob('*.kod'):
        code = path.read_text('latin-1')
        for name, parent in re.findall(r'^(\w+)\s+is\s+(\w+)', code, re.M):
            sources[name.lower()] = parent.lower(), code
    if not sources:
        sys.exit(f'{KOD_DIR} does not have any kod files')
    return sources


@lru_cache(maxsize=None)
def class_family(name):
    """Return a class followed by its parents in lowercase."""
    sources = read_sources()
    family = [name.lower()]
    while family[-1] in sources:
        parent, _ = sources[family[-1]]
        family.append(parent)
    return tuple(family)


def is_listed(table, owners, names):
    """Return whether one of these names is in a table.

    A name such as lamp.pbIsLit only counts for that owner.
    """
    return any(name in table or f'{owner}.{name}' in table
               for name in names for owner in owners)


def is_plain(value):
    """Return whether a value does not contain objects or timers."""
    tag, data = value
    return all(map(is_plain, data)) if tag == TAG_LIST else tag in PLAIN_TAGS


def is_compared(name, entry):
    """Return whether to compare a list entry.

    Skip entries with an object, such as the sound of a fountain.  A fountain
    adds its sound when it is placed.  Items for sale are the exception.
    """
    return name == 'plFor_sale' or (is_plain(entry) and entry != SIGNET_RING)


def is_custom_text(name, value):
    """Return whether an admin wrote this text.

    The game writes prPlayer_name on a tombstone when a player dies.
    """
    tag, data = value
    return name != 'prPlayer_name' and (
        tag == TAG_STRING or tag == TAG_RESOURCE and isinstance(data, int))


def type_of_change(game, object_id, name, value):
    """Return the type of change for a setting of an object.

    Return None for a setting to ignore.  Rooms and rules are objects too.
    """
    family = game.family(object_id)
    changing = is_listed(PLAY_SETTINGS, family, [name])
    if changing and not is_custom_text(name, value):
        return None
    if 'monster' in family:
        return next((change_type for change_type, names
                     in MONSTER_SETTINGS.items() if name in names), 'play')
    if 'room' in family:
        return type_of_room_change(game, family, name)
    if 'treasuretype' in family:
        return 'loot'
    if object_id not in game.rules.values():
        return 'objects'
    is_rule = RULE_CLASSES.intersection(family) or name in RULE_SETTINGS
    return 'rules' if is_rule else 'play'


def type_of_room_change(game, family, name):
    """Return the type of change for a setting of a room."""
    sources = read_sources()
    if name in CODE_WORDS and any(
            re.search(rf'({CODE_WORDS[name]})\b', sources[one][1], re.I)
            for one in family if one in sources):
        return 'play'  # The code of the room changes this list
    for change_type, names in ROOM_SETTINGS.items():
        if is_listed(names, family, [name]):
            return change_type
    # Settings that only some rooms have are for doors, switches, and puzzles
    all_rooms = game.setting_names['MonsterRoom']
    return 'rooms' if name in all_rooms else 'play'


def count_objects(game, object_ids):
    """Count objects by class.  A pile of 50 coins counts as 50."""
    counts = Counter()
    for object_id in object_ids:
        one = game.properties(object_id).get('piNumber', (TAG_INT, 1))
        counts[game.class_name(object_id)] += one[1]
    return counts


def temporary_objects(game, room):
    """Count the temporary objects in a room by class."""
    return count_objects(game, [
        object_id for object_id in game.contents(room)
        if game.is_temporary(room, object_id)])


def items_in(game, object_id):
    """Count the items in a chest by class."""
    if 'storagebox' not in game.family(object_id):
        return Counter()
    items = game.list_items(game.properties(object_id)['plPassive'])
    return count_objects(game, [item_id for _, item_id in items])


def light_changers(game, room):
    """Return which LIGHT_CHANGERS are in a room."""
    spells = game.list_items(
        game.properties(game.rooms[room])['plEnchantments'])
    # Each entry is [timer, spell, ...]
    present = [game.list_items(node)[1][1] for node in spells]
    present += game.contents(room)
    return LIGHT_CHANGERS.intersection(map(game.class_name, present))


def globes_outside(game):
    """Return the news globes outside of rooms by class and newsgroup."""
    globes = {}
    for globe_id in game.system_objects('plNewsgroups'):
        globe = game.properties(globe_id)
        if globe['poOwner'] == NIL:
            globes[game.class_name(globe_id), globe['piNews']] = globe_id
    return globes


def same_players(first_game, second_game):
    """Map the old object number of each player to the new one."""
    # The resource number of a player name never changes
    before, now = (
        {game.properties(player_id)['vrName']: player_id
         for player_id in game.system_objects('plUsers')}
        for game in (first_game, second_game))
    return {before[name]: now[name] for name in before if name in now}


def by_place(found, fields):
    """Index objects by the first fields of class, room, and place.

    A counter at the end of the key tells apart objects with the same fields.
    """
    numbers = {}
    older = Counter()
    for object_id, placed in found.items():
        key = placed[:fields]
        numbers[(*key, older[key])] = object_id
        older[key] += 1
    return numbers


def pair_up(first, second):
    """Match the objects of the first save with those of the second.

    1. The same class, room, and place
    2. NPCs and monsters that moved within their room
    3. NPCs and monsters in another room if they are the only ones of their
       class
    """
    names = [[placed.class_name for placed in found.values()]
             for found in (first, second)]
    first, second = dict(first), dict(second)
    pairs = {}
    for fields in 3, 2, 1:
        now = by_place(second, fields)
        for key, first_id in by_place(first, fields).items():
            can_move = 'monster' in class_family(key[0]) and (
                fields > 1 or all(one.count(key[0]) == 1 for one in names))
            if key in now and (fields == 3 or can_move):
                pairs[first_id] = now[key]
                del first[first_id], second[now[key]]
    return pairs


def values_to_hold(game):
    """Return the lists and chests to keep in memory.

    The keys are (object number, setting).  The setting is None for a chest.
    """
    rooms = [room for room in game.rooms if not room.renter]
    lasting = game.lasting_objects(rooms)
    owners = [*map(game.rooms.get, rooms), *game.rules.values(), *lasting]
    # Skip the quest steps because their NPCs are gone after the recreate
    values = {(object_id, name): value for object_id in owners
              for name, value in game.properties(object_id).items()
              if value[0] == TAG_LIST and name != 'plQuestNodeTemplates'
              and type_of_change(game, object_id, name, value) not in (
                  None, 'looks', 'play')}
    for object_id in lasting:
        if items_in(game, object_id):
            values[object_id, None] = TAG_OBJECT, object_id
    return values


def differing(name, value, now):
    """Return the parts of two values that are different.

    The order of a list doesn't count because it changes during play.
    """
    if TAG_LIST not in (value[0], now[0]):
        return value, now
    old, new = (Counter(data if tag == TAG_LIST else ())
                for tag, data in (value, now))
    only_old = tuple((old - new).elements())
    only_new = tuple((new - old).elements())
    if name == 'plSector_light_changes':
        # The game switches the light of a sector that is still in the list
        sectors = [entry[0] for _, entry in only_new]
        only_old = tuple(one for one in only_old if one[1][0] not in sectors)
        only_new = ()
    return (TAG_LIST, only_old), (TAG_LIST, only_new)


def command_value(value):
    """Format a value for an admin command."""
    return f'{TAG_NAMES[value[0]]} {value[1]}'


def setting_commands(target, name, value):
    """Return the admin commands that change a setting.

    The list is empty if a command can't do that.
    """
    tag, data = value
    if name == 'psCustomDesc' and tag == TAG_STRING:
        return [f'send object {target} SetCustomDesc text quote {data}']
    if tag in PLAIN_TAGS - {TAG_STRING}:
        return [f'set object {target} {name} {command_value(value)}']
    return []


def place_command(target, placed):
    """Return the admin command that puts an object in its room."""
    angle, row, col, fine_row, fine_col = placed.place
    return (f'send object 0 PutInRoom what object {target}'
            f' rid int {placed.room.number} row int {row} col int {col}'
            f' fine_row int {fine_row} fine_col int {fine_col}'
            f' angle int {angle}')


def move_commands(room_id, object_id, place):
    """Return the admin commands that move an object within its room.

    PutInRoom doesn't work if the object is already in the room.
    """
    angle, row, col, fine_row, fine_col = place
    return [f'send object {room_id} SomethingMoved what object {object_id}'
            f' new_row int {row} new_col int {col}'
            f' fine_row int {fine_row} fine_col int {fine_col}',
            f'send object {room_id} SomethingTurned what object {object_id}'
            f' new_angle int {angle}']


def restore_order(game, object_id):
    """Return a sort key that puts older objects first.

    A viewpoint globe goes right after the globe it is linked to.
    """
    _, target_id = game.properties(object_id).get('poTargetGlobe',
                                                  (TAG_NIL, object_id))
    return target_id, object_id


def where_is(game, object_id, placed, number):
    """Return the Where of an object."""
    _, row, col, *_ = placed.place
    name = game.properties(object_id).get('vrName', NIL)
    words = placed.class_name
    if name != NIL:
        words += f' {game.shown(name)}'
    return Where(placed.room.number, row, col, words, number)


def shown_place(placed):
    """Return the place of an object as readable text."""
    angle, row, col, fine_row, fine_col = placed.place
    return (f'room {placed.room.number} row {row} col {col}'
            f' fine_row {fine_row} fine_col {fine_col} angle {angle}')


class Comparison:
    """What changed between two saves and the commands to restore it."""

    def __init__(self, first_game, second_game):
        """Find the lists and chests that prepare kept in memory."""
        self.first = first_game
        self.second = second_game
        self.players = same_players(first_game, second_game)
        values = values_to_hold(first_game)
        held = second_game.list_items(second_game.properties(
            second_game.holding_spell())['plRecentCasters'])
        held = held[:len(values)][::-1]  # The newest is first
        same_tags = [tag for tag, _ in held] == [
            tag for tag, _ in values.values()]
        self.held = dict(zip(values, held)) if same_tags else {}

    def changes(self, room_numbers):
        """Return all changes or only the ones in these rooms."""
        rooms = [room for room in sorted(self.first.rooms)
                 if not room_numbers or room.number in room_numbers]
        changes = self.object_changes(rooms)
        for room in rooms:
            if room not in self.second.rooms:
                name = self.first.class_name(self.first.rooms[room])
                changes.append(Change(
                    'play' if room.renter else 'rooms',
                    Where(room.number, None, None, name, None),
                    '', 'rented' if room.renter else 'in the game',
                    'expired' if room.renter else 'missing', []))
            elif not room.renter:
                changes += self.room_changes(room)
        if not room_numbers:
            changes += self.rule_changes()
        return changes

    def object_changes(self, rooms):
        """Return the changes to the objects in these rooms."""
        # Look in all rooms because an admin may have moved an object
        in_both = [room for room in sorted(self.first.rooms)
                   if room in self.second.rooms and not room.renter]
        first = self.first.lasting_objects(in_both)
        second = self.second.lasting_objects(in_both)
        pairs = pair_up(first, second)
        changes = self.missing_objects({
            object_id: placed for object_id, placed in first.items()
            if object_id not in pairs and placed.room in rooms})
        for first_id, second_id in pairs.items():
            placed, now = first[first_id], second[second_id]
            if placed.room not in rooms:
                continue
            where = where_is(self.first, first_id, placed, second_id)
            if placed != now:
                commands = [place_command(second_id, placed)]
                if placed.room == now.room:
                    commands = move_commands(
                        self.second.rooms[now.room], second_id, placed.place)
                changes.append(Change(
                    'objects', where, 'place', shown_place(placed),
                    shown_place(now), commands))
            changes += self.setting_changes(where, first_id)
        only_second = second.keys() - pairs.values()
        return changes + self.new_objects({
            object_id: second[object_id] for object_id in only_second
            if second[object_id].room in rooms})

    def new_objects(self, found):
        """Return a change for each object that is only in the second save.

        Only the ones that RecreateAll made get a Delete command.
        """
        # RecreateAll makes the statistics object last.  Objects with a higher
        # number were placed later
        last_id = self.second.system_objects('poStatistics')[0]
        changes = []
        for object_id, placed in sorted(found.items()):
            change_type, commands = 'play', []
            if object_id < last_id:
                change_type = 'removed'
                commands = [f'send object {object_id} Delete']
            changes.append(Change(
                change_type,
                where_is(self.second, object_id, placed, object_id),
                '', 'missing', 'in the room', commands))
        return changes

    def missing_objects(self, missing):
        """Return a change for each object that is only in the first save."""
        # News globes keep their posts but are not in a room after the recreate
        globes = globes_outside(self.second)
        changes = []
        previous_id = None
        for object_id, placed in sorted(
                missing.items(),
                key=lambda item: restore_order(self.first, item[0])):
            where = where_is(self.first, object_id, placed, None)
            settings = self.first.properties(object_id)
            items = items_in(self.first, object_id)
            _, old_id = self.held.get((object_id, None), NIL)
            if not old_id or items_in(self.second, old_id) != items:
                old_id = globes.get(
                    (placed.class_name, settings.get('piNews')))
            commands = []
            if old_id:
                commands = [place_command(old_id, placed)]
            elif not items:
                commands = self.create_commands(object_id, placed, previous_id)
                previous_id = object_id if commands else previous_id
            words = ['in the room']
            words += [self.first.shown(value)
                      for name, value in settings.items()
                      if name != 'vrName' and is_custom_text(name, value)]
            words += [f'with {number} {name}'
                      for name, number in sorted(items.items())]
            changes.append(Change(
                'objects', where, '', ', '.join(words), 'missing', commands))
            if commands and not old_id:
                changes += self.lists_not_held(object_id, where)
        return changes

    def lists_not_held(self, object_id, where):
        """Return a change for each list that a new object can't get back."""
        return [
            Change('objects', where, name, self.first.shown(
                (TAG_LIST, self.first.entries(name, value))), 'missing', [])
            for name, value in self.settings_to_create(object_id)
            if value[0] == TAG_LIST
            and not self.list_commands('$OBJ', object_id, name)]

    def settings_to_create(self, object_id):
        """Return the name and value of each setting to copy to a new object.

        Timers are left to the game.  So are lists and objects that are NIL.
        """
        class_name = self.first.class_name(object_id)
        names = set(self.second.setting_names[class_name]) - GAME_SETTINGS
        if 'monster' in class_family(class_name):
            names &= RANDOM_SETTINGS.union(*MONSTER_SETTINGS.values())
        return [
            (name, value)
            for name, value in self.first.properties(object_id).items()
            if name in names and value[0] != TAG_TIMER
            and (value != NIL or not name.startswith(('pl', 'po', 'pt')))]

    def create_commands(self, object_id, placed, previous_id):
        """Return the admin commands that create a missing object.

        The list is empty if commands can't do that.  $OBJ is the last object
        that was created.  In "create object" itself it is still the previous
        one.
        """
        if placed.class_name not in self.second.setting_names:
            return []  # The class is gone from the code
        create = f'create object {placed.class_name}'
        if placed.class_name == 'OrnamentalObject':
            create += ' type int 1'  # Any type works.  The settings replace it
        commands = []
        for name, (tag, data) in self.settings_to_create(object_id):
            if tag == TAG_LIST:
                commands += self.list_commands('$OBJ', object_id, name)
            elif name in CREATE_PARAMETERS and tag == TAG_INT:
                create += f' {CREATE_PARAMETERS[name]} int {data}'
            elif name == 'poTemplate':  # The food of a dispenser
                create += f' classtype class {self.first.class_name(data)}'
            elif name == 'poTargetGlobe' and data == previous_id:
                create += ' target object $OBJ'
            elif name == 'poOriginal' and data in self.players:  # A statue
                commands.append(
                    f'set object $OBJ {name} object {self.players[data]}')
            else:
                command = setting_commands('$OBJ', name, (tag, data))
                if not command:
                    return []
                commands += command
        # Place it last because the room reads some of the settings
        return [create, *commands, place_command('$OBJ', placed)]

    def room_changes(self, room):
        """Return the changes to a room and its temporary objects."""
        first_id, second_id = self.first.rooms[room], self.second.rooms[room]
        where = Where(room.number, None, None,
                      self.first.class_name(first_id), second_id)
        changers = (light_changers(self.first, room)
                    | light_changers(self.second, room))
        changes = []
        for change in self.setting_changes(where, first_id):
            if change.setting == 'piBaseLight' and changers:
                cause = ' and '.join(sorted(changers))
                change = change._replace(
                    now=f'{change.now}, {cause} in the room', commands=[])
            changes.append(change)
        first, second = (temporary_objects(game, room)
                         for game in (self.first, self.second))
        return changes + [
            Change('play', where._replace(name=name, number=None),
                   'number', first[name], second[name], [])
            for name in sorted(first - second)]

    def rule_changes(self):
        """Return the changes to the game rules."""
        first, second = self.first.rules, self.second.rules
        return [change for name in first if name in second
                for change in self.setting_changes(
                    Where(None, None, None, name, second[name]), first[name])]

    def setting_changes(self, where, first_id):
        """Return a change for each setting that is different."""
        settings = self.first.settings(first_id)
        settings_now = self.second.settings(where.number)
        names_now = self.second.properties(where.number)
        # Quests refer to their steps by position.  The old ones only work with
        # the same steps
        same_steps = (settings.get('plQuestNodeTemplates')
                      == settings_now.get('plQuestNodeTemplates'))
        changes = []
        for name, value in settings.items():
            change_type = type_of_change(self.first, first_id, name, value)
            before, now = differing(name, value, settings_now.get(name, NIL))
            if not change_type or before == now:
                continue
            shown_now, commands = self.second.shown(now), []
            if name not in names_now:
                shown_now = 'missing'  # The setting is gone from the code
            elif change_type != 'play' and name in ROOM_LISTS:
                commands = [
                    f'send object {where.number} '
                    + ROOM_LISTS[name].format(*map(command_value, entry))
                    for _, entry in before[1]]
            elif change_type != 'play' and TAG_LIST in (before[0], now[0]):
                if same_steps or name != 'plQuestTemplates':
                    commands = self.list_commands(where.number, first_id, name)
            elif change_type != 'play':
                commands = setting_commands(where.number, name, value)
            changes.append(Change(
                change_type, where, name, self.first.shown(before), shown_now,
                commands))
        return changes

    def list_commands(self, target, object_id, name):
        """Return the admin commands that restore an old list.

        The result is empty if the list is not in memory.
        """
        entries = self.first.entries(
            name, self.first.properties(object_id)[name])
        first_node = NIL
        if entries:
            held = self.second.nodes(self.held.get((object_id, name), NIL))
            # Skip the sounds of old decorations at the start
            nodes = [node for node, item in held
                     if is_compared(name, self.second.comparable(item))]
            first_node = TAG_LIST, nodes[0] if nodes else None
            if not nodes or self.second.comparable(first_node) != (
                    TAG_LIST, entries):
                return []
        commands = [f'set object {target} {name} {command_value(first_node)}']
        if name == 'plLooping_sounds':
            # Add the sounds of the new decorations, such as a fountain
            commands += [
                f'send object {target} AddLoopingSound'
                f' lSoundData {command_value(one)}'
                for one in self.second.list_items(
                    self.second.properties(target)[name])
                if not is_plain(self.second.comparable(one))]
        return commands


def write_lines(output, lines):
    """Write lines to a new file."""
    # A Linux server can't read Windows line endings
    with open(output, 'w', encoding='latin-1', newline='\n') as file:
        file.writelines(f'{line}\n' for line in lines)


def write_table(output, changes):
    """Write the changes to a CSV file."""
    with open(output, 'w', encoding='latin-1', newline='') as file:
        table = csv.writer(file, lineterminator='\n')
        table.writerow([
            'type', *Where._fields, 'setting', 'before', 'now', 'commands'])
        table.writerows([change.type, *change.where, *change[2:5],
                         '; '.join(change.commands)] for change in changes)


def print_change(change):
    """Print a change on one line."""
    place = [f'{word} {number} ' for word, number in zip(
        Where._fields, change.where[:3]) if number is not None]
    line = ''.join(place) + change.where.name
    if change.where.number is not None:
        line += f', object {change.where.number}'
    words = f'{change.setting} {change.before}'.strip()
    print(' ', textwrap.shorten(
        f'{line}: {words}, now {change.now}', PRINTED_WIDTH,
        placeholder=' ...'))


def parse_arguments():
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='action', metavar='action')
    actions.required = True
    for action, types, output in (
            ('prepare', None, 'prepare.txt'),
            ('report', ALL_TYPES, 'report.csv'),
            ('restore', RESTORED_TYPES, 'restore.txt')):
        one = actions.add_parser(action)
        one.add_argument('before', type=Path)
        if types:
            one.add_argument('after', type=Path)
            one.add_argument(
                '--types', nargs='+', choices=types, default=types)
            one.add_argument('--rooms', nargs='+', type=int)
        one.add_argument(
            'output', type=Path, nargs='?', default=Path(output))
    arguments = parser.parse_args()
    if arguments.output.exists():
        parser.error(f'{arguments.output} exists.  Choose another file name')
    return arguments


def main():
    """Run prepare, report, or restore."""
    arguments = parse_arguments()
    first_game = SavedGame(arguments.before)
    if arguments.action == 'prepare':
        if first_game.properties(SYSTEM_ID)['piHour'] == (TAG_INT, 23):
            sys.exit('It is almost midnight in the game.  Save after midnight')
        attack = first_game.properties(first_game.rules['NodeAttack'])
        if attack['poAttackedNode'] != NIL:
            sys.exit('A mana node is under attack.  Save when that is over')
        values = values_to_hold(first_game).values()
        write_lines(arguments.output, [
            f'send object {first_game.holding_spell()}'
            f' NewCaster who {command_value(value)}' for value in values])
        print('Lists and chests to keep in memory:', len(values))
        return
    numbers = {room.number for room in first_game.rooms}
    for number in arguments.rooms or ():
        if number not in numbers:
            sys.exit(f'Room {number} is not in {arguments.before}')
    comparison = Comparison(first_game, SavedGame(arguments.after))
    changes = sorted(comparison.changes(arguments.rooms),
                     key=lambda change: ALL_TYPES.index(change.type))
    counts = Counter(change.type for change in changes)
    changes = [one for one in changes if one.type in arguments.types]
    if arguments.action == 'report':
        write_table(arguments.output, changes)
    else:
        write_lines(arguments.output, [
            line for change in changes if change.commands
            for line in (*change.commands, '')])
        print('Lists and chests still in memory:', len(comparison.held))
    for change_type in ALL_TYPES:
        left_out = '' if change_type in arguments.types else ', left out'
        print(f'{change_type}: {counts[change_type]}{left_out}')
    by_hand = [one for one in changes if not one.commands]
    if arguments.action == 'restore' and by_hand:
        print('Restore these by hand:')
        for change in by_hand:
            print_change(change)


if __name__ == '__main__':
    main()
