from django.db import models
from django.conf import settings
from os import path
import json
from datetime import datetime
from .fediverse import FediverseActor

def get_upload_path(self, filename):
    '''
    self: model instance
    filename: string
    '''
    datadir = settings.MESSY_FEDIVERSE.get('DATADIR', settings.MEDIA_ROOT)
    datadir = path.relpath(datadir, settings.MEDIA_ROOT)
    now = datetime.now()
    return path.join(datadir, 'activity', now.strftime('%Y/%m/%d'), filename)

class FederatedEndpoint(models.Model):
    uri = models.URLField('URL', unique=True, null=False, blank=False)
    disabled = models.BooleanField('Disabled', default=False, null=False)
    def __str__(self):
        name = ''
        if self.disabled:
            name = '[X] '
        return name + self.uri

class Activity(models.Model):
    class Meta:
        verbose_name_plural = 'Activities'
    
        indexes = [
            models.Index(fields=['incoming', 'disabled', 'activity_type', 'public', 'id']),
        ]

    
    TYPES = (
        ('',             ''),
        ## Was fetched by us
        ('CCH',     'Cache'),
        ## To be processed by background worker
        ('PRQ', 'Pending request'),
        ## Validation failed
        ('INV',   'Invalid'),
        ('FOL',    'Follow'),
        ('UNF',  'Unfollow'),
        ('UND',      'Undo'),
        ## Usually 'accept' response to follow request
        ('ACC',    'Accept'),
        ('CRE',    'Create'),
        ('UPD',    'Update'),
        ## Actually not used by activities, belongs to object
        ('NTE',      'Note'),
        ('DEL',    'Delete'),
        ## Not used by activities, belongs to deleted object
        ('TOM', 'Tombstone'),
        ('LKE',      'Like'),
        ('ANN',  'Announce'),
        ('BLK',     'Block'),
    )
    
    OBJ_TYPES = (
        ('', ''),
        ('NTE', 'Note'),
        ('ART', 'Article'),
        ('VDO', 'Video'),
        ('UNK', 'Unknown'),
    )
    
    PROC_STATUSES = (
        (0,   'Unprocessed'),
        (10,   'Processing'),
        (20,         'Done'),
    )
    
    ts = models.DateTimeField('Timestamp', auto_now_add=True)
    uri = models.URLField('Activity URI', unique=True, null=False)
    activity_type = models.CharField('Type', choices=TYPES, max_length=3, null=False, default='', blank=True)
    object_type = models.CharField('Object Type', max_length=16, null=False, default='', blank=True)
    actor_uri = models.URLField('Actor URI', null=False, default='', blank=True)
    object_uri = models.URLField('Object URI', null=False, default='', blank=True, db_index=True)
    context = models.CharField('Context', null=False, default='', blank=True, max_length=255, db_index=True)
    in_reply_to_uri = models.URLField('In reply to', null=False, default='', blank=True)
    ## For old versions when activity jsons were stored in files
    self_json = models.FileField('Raw JSON', upload_to=get_upload_path, null=True, blank=True)
    ## Activity json data
    activity_data = models.JSONField('Activity data', null=True, blank=True)
    ## Is incoming or outgoing activity
    incoming = models.BooleanField('Is incoming', default=False, null=False)
    ## Altered when new comment or other activity is added into thread.
    thread_updated_at = models.DateTimeField('Thread updated at', auto_now_add=True)
    updated_by_activity_uri = models.URLField('Updated by activity', null=False, default='',
        max_length=255, blank=True)
    ## Used for internal moderation
    disabled = models.BooleanField('Disabled', default=False, null=False)
    ## Non public posts will not be seen from the web interface
    ## but will still appear in federation.
    public = models.BooleanField('Public', default=True, null=False, db_default=True)
    processing_status = models.IntegerField(
        'Processing status',
        default=0, null=False, blank=True
    )
    _uniqid = None
    
    @property
    def uniqid(self):
        '''
        Get uniqid from self URI if activity is outgoing.
        If URI is https://example.com/foo/bar/ then 'bar' is returned.
        For incoming activities new uniqid is generated.
        '''
        if self.incoming:
            if not self._uniqid:
                self._uniqid = FediverseActor.uniqid()
            return self._uniqid
        else:
            return (
                path.basename(self.uri)
                ## If ends with slash
                or path.basename(path.dirname(self.uri))
                ## Fallback
                or FediverseActor.uniqid()
            )
    
    def get_absolute_url(self):
        from .urls import reverse
        from urllib.parse import urlencode
        
        if (self.activity_data and self.activity_data.get('object')
            and type(self.activity_data['object']) is dict
            and self.activity_data['object'].get('type')
            and self.activity_data['object'].get('id')):
        
            if self.incoming:
                if not self.in_reply_to_uri and self.context:
                    return reverse('outbox') + '?' + urlencode({'thread': self.context})
                else:
                    return reverse('interact') + '?' + urlencode({'acct': self.activity_data['object']['id']})
            else:
                if self.activity_data['object']['type'] == 'Note':
                    return self.activity_data['object']['id']
        
        if self.object_uri:
            return reverse('interact') + '?' + urlencode({'acct': self.object_uri})
        else:
            return reverse('interact') + '?' + urlencode({'acct': self.uri})
    
    def get_dict(self):
        '''
        Get activity dict.
        '''
        
        activity = self.activity_data
        
        if not activity:
            activity = {
                "@context": "https://www.w3.org/ns/activitystreams",
                "_static": False
            }
        
        ## Updating dict values from DB
        if self.uri:
            activity['id'] = self.uri
        if self.activity_type:
            activity['type'] = dict(Activity.TYPES).get(self.activity_type, '')
        if self.actor_uri:
            activity['actor'] = self.actor_uri
        if self.object_uri:
            if 'object' in activity and type(activity['object']) is dict:
                activity['object']['id'] = self.object_uri
            else:
                activity['object'] = self.object_uri
        
        if 'object' in activity and type(activity['object']) is dict:
            if self.context:
                activity['object']['context'] = activity['object']['conversation'] = self.context
        
        return activity
    
    @classmethod
    async def get_note_activity(cls, object_uri, fediverseUser):
        '''
        Get "Note" activity by object_uri.
        object_uri: string object URI
        fedierseUser: object, Fediverse instance.
        Returns Activity instance.
        '''
        objects = cls.objects.filter(
            object_uri=object_uri,
            disabled=False,
            # activity_type='CRE',
            actor_uri=fediverseUser.id,
            incoming=False,
            # context=object_uri
        ).order_by('-pk')
        
        activity = None
        async for item in objects.aiterator():
            activityDict = item.get_dict()
            if 'object' in activityDict and type(activityDict['object']) is dict:
                # if activityDict['object'].get('type') == 'Note':
                if activityDict['object'].get('id') == object_uri:
                    activity = item
                    break
        return activity
    
    @classmethod
    def q_deleted(cls):
        '''Subquery for deleted. Usage:
        Activity.objects.filter(~Activity.q_deleted(), object_uri='https://example.com')
        '''
        return models.Exists(cls.objects.filter(
            object_uri=models.OuterRef('object_uri'),
            activity_type='DEL',
            actor_uri=models.OuterRef('actor_uri'),
            disabled=False,
            pk__gt=models.OuterRef('pk'),
        ))
    
    @classmethod
    def q_undone(cls):
        '''Subquery for undone activity. Usage:
        Activity.objects.filter(~Activity.q_undone(), object_uri='https://example.com')
        '''
        return models.Exists(cls.objects.filter(
            activity_type='UND',
            uri=models.OuterRef('uri'),
            incoming=False,
            actor_uri=models.OuterRef('actor_uri'),
            pk__gt=models.OuterRef('pk'),
        ))
    
    @classmethod
    def q_actual(cls):
        '''Query to exclude old versions.'''
        return models.Q(updated_by_activity_uri='') | models.Q(updated_by_activity_uri__isnull=True)
    
    @classmethod
    def q_initial(cls):
        '''Select thread starting messages.'''
        return models.Q(in_reply_to_uri='') | models.Q(in_reply_to_uri__isnull=True)
    
    def __str__(self):
        action = dict(Activity.TYPES).get(self.activity_type, '')
        ts = self.ts.strftime('%Y-%m-%d %H:%M:%S')
        return f'{ts} {action} {self.uri}'
    
class Tag(models.Model):
    '''
    User-created list used for bookmarking fediverse objects.
    '''
    name = models.CharField('Name', max_length=255, null=False, blank=False)
    title = models.CharField('Title', max_length=255, null=False, blank=True, default='')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='User',
        null=False,
        related_name='messy_fediverse_tags',
        on_delete=models.CASCADE
    )
    created_at = models.DateTimeField('Created at', auto_now_add=True)
    
    class Meta:
        ordering = ('-pk',)
        constraints = [
            models.UniqueConstraint(fields=('user', 'name'), name='tag_unique_name_per_user')
        ]
    
    def __str__(self):
        return self.title or self.name

class TaggedObject(models.Model):
    '''
    Reference to an activitypub object saved into a Tag (list).
    The same activitypub object can be present in multiple tags.
    '''
    tag = models.ForeignKey(
        Tag,
        verbose_name='Tag',
        null=False,
        related_name='items',
        on_delete=models.CASCADE
    )
    object_uri = models.URLField('Object URI', null=False, blank=False, db_index=True)
    ## Who tagged the object. For now is the same as tag.user,
    ## kept in case tags are shared by multiple users later.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name='User',
        null=False,
        related_name='messy_fediverse_tagged_objects',
        on_delete=models.CASCADE
    )
    ## Activitypub object type like 'Person', 'Note', 'Article', 'Video'.
    ## Stored for convenient filtering by type.
    object_type = models.CharField('Object Type', max_length=64, null=False, blank=True, default='')
    ## Reusable storage for per-object tracking data of various tasks,
    ## e.g. groups keep 'last_checked_uri' here.
    meta = models.JSONField('Meta', null=False, blank=True, default=dict)
    created_at = models.DateTimeField('Created at', auto_now_add=True)
    
    class Meta:
        ordering = ('-pk',)
        constraints = [
            models.UniqueConstraint(fields=('tag', 'object_uri'), name='tagged_object_unique_object_per_tag')
        ]
    
    def __str__(self):
        return self.object_uri

class Group(models.Model):
    '''
    An automated group which boosts root messages of threads
    where its members (persons from a tag) comment.
    For now groups act through an external Mastodon account.
    '''
    name = models.CharField('Name', max_length=255, null=False, blank=False, unique=True)
    tag = models.ForeignKey(
        Tag,
        verbose_name='Tag',
        null=False,
        related_name='groups',
        on_delete=models.CASCADE
    )
    enabled = models.BooleanField('Enabled', default=True, null=False)
    mastodon_base_url = models.URLField('Mastodon base URL', null=False, blank=False)
    mastodon_access_token = models.CharField('Mastodon access token', max_length=255, null=False, blank=False)
    created_at = models.DateTimeField('Created at', auto_now_add=True)
    updated_at = models.DateTimeField('Updated at', auto_now=True)
    
    class Meta:
        ordering = ('-pk',)
    
    def __str__(self):
        return self.name

class GroupBoost(models.Model):
    '''
    Record of a root message boosted by a group,
    used to avoid boosting the same root twice.
    '''
    group = models.ForeignKey(
        Group,
        verbose_name='Group',
        null=False,
        related_name='boosts',
        on_delete=models.CASCADE
    )
    root_uri = models.URLField('Root URI', null=False, blank=False)
    comment_uri = models.URLField('Comment URI', null=False, blank=True, default='')
    reblog_id = models.CharField('Reblog ID', max_length=128, null=False, blank=True, default='')
    created_at = models.DateTimeField('Created at', auto_now_add=True)
    
    class Meta:
        ordering = ('-pk',)
        constraints = [
            models.UniqueConstraint(fields=('group', 'root_uri'), name='group_boost_unique_root')
        ]
    
    def __str__(self):
        return self.root_uri

class Follower(models.Model):
    uri = models.URLField('Actor URI', unique=True, null=False)
    ## Whom they follow
    object_uri = models.URLField('Followed object URI', null=False, default='', blank=True)
    activity = models.OneToOneField(Activity, null=True, blank=True, on_delete=models.SET_NULL)
    endpoint = models.ForeignKey(FederatedEndpoint, null=True, blank=True, on_delete=models.SET_NULL)
    disabled = models.BooleanField('Disabled', default=False, null=False)
    accepted = models.BooleanField('Accepted', default=False, null=False)
    
    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        
        ## Copy of loaded values to use for comparison in save()
        ## https://docs.djangoproject.com/en/4.1/ref/models/instances/#customizing-model-loading
        instance._loaded_values = dict(zip(field_names, values))
        
        return instance
    
    def save(self, *args, **kwargs):
        ## If modifying
        if not self._state.adding:
            if not self.disabled:
                if self.accepted and self.accepted != self._loaded_values['accepted']:
                    ## "accepted" value changed
                    pass
        
        return super().save(*args, **kwargs)
    
    def __str__(self):
        name = ''
        if self.disabled:
            name = '[X] '
        return name + self.uri
